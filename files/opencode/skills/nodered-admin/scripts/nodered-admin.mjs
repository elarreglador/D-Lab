#!/usr/bin/env node
// Node-RED Admin API helper. No dependencies, no Kubernetes, no secrets output.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const API_VERSION = "v2";
const CLIENT_ID = "node-red-admin";
const SCOPE = "flows.read flows.write";
const DEPLOYMENT_TYPES = new Set(["nodes", "flows", "full"]);
const SENSITIVE_KEYS = new Set([
  "access_token", "accessToken", "refresh_token", "refreshToken",
  "authorization", "Authorization", "auth", "password", "pass", "passwd",
  "secret", "secrets", "token", "tokens", "apiKey", "api_key", "key",
  "credentials", "credentialSecret", "credential_secret",
  "NODERED_ADMIN_PASSWORD", "NODERED_ADMIN_TOKEN", "NODERED_OPENCODE_PASSWORD",
  "NODERED_PASSWORD", "OPENCODE_PASSWORD", "PROVISION_API_TOKEN",
  "nodered-settings", "credentials.json", "flows.json"
]);

function baseUrl() {
  return (process.env.NODERED_ADMIN_URL || "http://nodered.pods.svc:1880").replace(/\/+$/, "");
}

function username() {
  return process.env.NODERED_ADMIN_USERNAME || "opencode";
}

function password() {
  const value = process.env.NODERED_ADMIN_PASSWORD;
  if (!value) throw new Error("NODERED_ADMIN_PASSWORD is required");
  return value;
}

function sanitize(value) {
  if (Array.isArray(value)) return value.map(sanitize);
  if (!value || typeof value !== "object") return value;
  const out = {};
  for (const [key, val] of Object.entries(value)) {
    if (SENSITIVE_KEYS.has(key)) continue;
    out[key] = sanitize(val);
  }
  return out;
}

function safeError(error) {
  const message = error?.message || String(error);
  return message
    .replace(/Bearer\s+[^\s]+/gi, "Bearer <redacted>")
    .replace(/access_token["'=:\s]+[^,\s}]+/gi, "access_token=<redacted>")
    .replace(/NODERED_ADMIN_PASSWORD["'=:\s]+[^,\s}]+/gi, "NODERED_ADMIN_PASSWORD=<redacted>")
    .replace(/credentialSecret["'=:\s]+[^,\s}]+/gi, "credentialSecret=<redacted>");
}

async function requestToken() {
  const body = new URLSearchParams({
    client_id: CLIENT_ID,
    grant_type: "password",
    scope: SCOPE,
    username: username(),
    password: password()
  });
  const response = await fetch(`${baseUrl()}/auth/token`, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      "Accept": "application/json"
    },
    body,
    signal: AbortSignal.timeout(15000)
  });
  if (!response.ok) throw new Error(`token request failed: HTTP ${response.status}`);
  const json = await response.json();
  if (!json?.access_token) throw new Error("token request failed: missing access token");
  return json.access_token;
}

async function revokeToken(token) {
  if (!token) return;
  const body = new URLSearchParams({ token });
  try {
    await fetch(`${baseUrl()}/auth/revoke`, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${token}`,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json"
      },
      body,
      signal: AbortSignal.timeout(10000)
    });
  } catch {
    // Best effort: no revocar no debe ocultar el resultado principal ni imprimir token.
  }
}

async function api(token, method, path, { body, headers = {}, apiVersion = API_VERSION } = {}) {
  const response = await fetch(`${baseUrl()}${path}`, {
    method,
    headers: {
      "Authorization": `Bearer ${token}`,
      "Accept": "application/json",
      "Node-RED-API-Version": apiVersion,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...headers
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    signal: AbortSignal.timeout(30000)
  });
  const text = await response.text();
  let json = null;
  if (text) {
    try { json = JSON.parse(text); } catch { json = null; }
  }
  if (!response.ok) throw new Error(`Node-RED API ${method} ${path} failed: HTTP ${response.status}`);
  return json;
}

async function readJsonFile(file) {
  const text = await readFile(file, "utf8");
  const value = JSON.parse(text);
  if (value === null || typeof value !== "object") throw new Error(`invalid JSON object: ${file}`);
  return value;
}

function assertFlow(flow, { global = false } = {}) {
  if (!flow || typeof flow !== "object" || Array.isArray(flow)) throw new Error("flow must be a single object");
  if (!global && !Array.isArray(flow.nodes)) throw new Error("flow.nodes must be an array");
  return flow;
}

async function currentFlows(token) {
  const result = await api(token, "GET", "/flows");
  if (!result || !Array.isArray(result.flows)) throw new Error("GET /flows v2 failed");
  return result;
}

async function currentFlow(token, id) {
  const result = await api(token, "GET", `/flow/${encodeURIComponent(id)}`);
  if (!result || typeof result !== "object") throw new Error(`GET /flow/${id} failed`);
  return result;
}

async function writeBackup(kind, payload) {
  const dir = tmpdir();
  await mkdir(dir, { recursive: true });
  const file = join(dir, `nodered-admin-backup-${kind}-${Date.now()}.json`);
  await writeFile(file, `${JSON.stringify(sanitize(payload), null, 2)}\n`, { encoding: "utf8", mode: 0o600 });
  return file;
}

function output(value) {
  process.stdout.write(`${JSON.stringify(sanitize(value), null, 2)}\n`);
}

async function listFlows(token) {
  const current = await currentFlows(token);
  output(current);
  return current;
}

async function getFlow(token, id) {
  if (!id) throw new Error("get requires <flow-id>");
  const flow = await currentFlow(token, id);
  output(flow);
  return flow;
}

async function createFlow(token, file) {
  if (!file) throw new Error("create requires <flow.json>");
  const flow = assertFlow(await readJsonFile(file));
  const created = await api(token, "POST", "/flow", { body: flow });
  const id = created?.id;
  if (!id) throw new Error("POST /flow did not return id");
  const verified = await currentFlow(token, id);
  output({ id, verified });
  return verified;
}

async function updateFlow(token, id, file) {
  if (!id || !file) throw new Error("update requires <flow-id> <flow.json>");
  const flow = assertFlow(await readJsonFile(file), { global: id === "global" });
  const before = await currentFlow(token, id);
  const backup = await writeBackup("update", { flow: before, current: await currentFlows(token) });
  const updated = await api(token, "PUT", `/flow/${encodeURIComponent(id)}`, { body: flow });
  const after = await currentFlow(token, updated?.id || id);
  output({ id: updated?.id || id, backup, verified: after });
  return after;
}

async function deleteFlow(token, id, yes) {
  if (!id) throw new Error("delete requires <flow-id>");
  if (id === "global") throw new Error("DELETE /flow/global is not allowed");
  if (!yes) throw new Error("delete requires explicit confirmation: --yes");
  const before = await currentFlow(token, id);
  const current = await currentFlows(token);
  const backup = await writeBackup("delete", { flow: before, current });
  await api(token, "DELETE", `/flow/${encodeURIComponent(id)}`);
  const after = await currentFlows(token);
  if (after.flows.some((flow) => flow?.id === id)) throw new Error("delete verification failed");
  output({ id, backup, deleted: true, verified: true });
}

async function syncFull(token, file, { yes, deploymentType }) {
  if (!file) throw new Error("sync-full requires <complete-flows.json>");
  if (!yes) throw new Error("sync-full requires explicit confirmation: --yes");
  if (!DEPLOYMENT_TYPES.has(deploymentType)) throw new Error("deployment-type must be nodes, flows or full");
  if (deploymentType === "full" && !yes) throw new Error("full requires explicit confirmation");
  const input = await readJsonFile(file);
  const flows = Array.isArray(input.flows) ? input.flows : Array.isArray(input) ? input : null;
  if (!flows) throw new Error("complete-flows.json must be a v2 object with flows or a complete flows array");
  const current = await currentFlows(token);
  const backup = await writeBackup("sync-full", current);
  const body = {
    rev: current.rev,
    flows
  };
  if (Object.hasOwn(input, "credentials")) body.credentials = input.credentials;
  const result = await api(token, "POST", "/flows", {
    body,
    headers: { "Node-RED-Deployment-Type": deploymentType }
  });
  const verified = await currentFlows(token);
  output({ backup, rev: result?.rev, verified: { rev: verified.rev, count: verified.flows.length } });
}

function parseArgs(argv) {
  const args = { _: [], yes: false, deploymentType: "nodes" };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--yes") args.yes = true;
    else if (arg === "--deployment-type") args.deploymentType = argv[++i];
    else if (arg?.startsWith("--deployment-type=")) args.deploymentType = arg.slice("--deployment-type=".length);
    else args._.push(arg);
  }
  return args;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const [command, ...rest] = args._;
  if (!command || !["list", "get", "create", "update", "delete", "sync-full"].includes(command)) {
    throw new Error("usage: list | get <id> | create <flow.json> | update <id> <flow.json> | delete <id> --yes | sync-full <complete-flows.json> --yes [--deployment-type nodes|flows|full]");
  }
  // Sin reintentos agresivos: Node-RED limita intentos fallidos de login.
  let token = null;
  try {
    token = await requestToken();
    if (command === "list") await listFlows(token);
    else if (command === "get") await getFlow(token, rest[0]);
    else if (command === "create") await createFlow(token, rest[0]);
    else if (command === "update") await updateFlow(token, rest[0], rest[1]);
    else if (command === "delete") await deleteFlow(token, rest[0], args.yes);
    else if (command === "sync-full") await syncFull(token, rest[0], { yes: args.yes, deploymentType: args.deploymentType });
  } finally {
    await revokeToken(token);
  }
}

main().catch((error) => {
  process.stderr.write(`${safeError(error)}\n`);
  process.exitCode = 1;
});
