import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("./nodered-admin.mjs", import.meta.url));

async function fakeNodeRed() {
  const calls = [];
  const server = createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => {
      calls.push({ method: req.method, url: req.url, body, authorization: req.headers.authorization });
      res.setHeader("Content-Type", "application/json");
      if (req.method === "POST" && req.url === "/auth/token") {
        res.end(JSON.stringify({ access_token: "test-token", expires_in: 60, token_type: "Bearer" }));
        return;
      }
      if (req.method === "POST" && req.url === "/auth/revoke") {
        res.end("{}");
        return;
      }
      if (req.method === "GET" && req.url === "/flows") {
        res.end(JSON.stringify({
          rev: "rev-1",
          flows: [{ id: "f1", type: "tab", label: "Test", credentials: { secret: "hidden" }, credentialSecret: "hidden" }],
          credentials: { "$": "hidden" }
        }));
        return;
      }
      if (req.method === "GET" && req.url === "/flow/f1") {
        res.end(JSON.stringify({ id: "f1", type: "tab", label: "Test", nodes: [], configs: [] }));
        return;
      }
      res.statusCode = 404;
      res.end("{}");
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return { server, calls, url: `http://127.0.0.1:${server.address().port}` };
}

async function run(url, args, extraEnv = {}) {
  const child = spawn(process.execPath, [script, ...args], {
    env: {
      ...process.env,
      NODERED_ADMIN_URL: url,
      NODERED_ADMIN_USERNAME: "opencode",
      NODERED_ADMIN_PASSWORD: "not-a-real-secret",
      ...extraEnv
    },
    stdio: ["ignore", "pipe", "pipe"]
  });
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (chunk) => { stdout += chunk; });
  child.stderr.on("data", (chunk) => { stderr += chunk; });
  const code = await new Promise((resolve) => child.on("close", resolve));
  return { code, stdout, stderr };
}

test("list obtains token, sanitizes output and revokes token", async () => {
  const { server, calls, url } = await fakeNodeRed();
  try {
    const result = await run(url, ["list"]);
    assert.equal(result.code, 0, result.stderr);
    assert.ok(!result.stdout.includes("test-token"));
    assert.ok(!result.stdout.includes("not-a-real-secret"));
    assert.ok(!result.stdout.includes("NODERED_ADMIN_PASSWORD"));
    assert.ok(!result.stdout.includes("access_token"));
    assert.ok(!result.stdout.includes("credentialSecret"));
    assert.ok(!result.stdout.includes("credentials"));
    assert.ok(!result.stdout.includes("hidden"));
    assert.ok(!result.stderr.includes("test-token"));
    assert.ok(!result.stderr.includes("not-a-real-secret"));
    const json = JSON.parse(result.stdout);
    assert.equal(json.rev, "rev-1");
    assert.equal(json.flows[0].id, "f1");
    assert.equal(calls[0].url, "/auth/token");
    assert.match(calls[0].body, /client_id=node-red-admin/);
    assert.match(calls[0].body, /grant_type=password/);
    assert.match(calls[0].body, /scope=flows\.read\+flows\.write/);
    assert.equal(calls.at(-1).url, "/auth/revoke");
    assert.equal(calls.at(-1).authorization, "Bearer test-token");
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test("delete requires explicit confirmation and no output secrets", async () => {
  const { server, calls, url } = await fakeNodeRed();
  try {
    const result = await run(url, ["delete", "f1"]);
    assert.notEqual(result.code, 0);
    assert.match(result.stderr, /explicit confirmation/);
    assert.ok(!result.stderr.includes("test-token"));
    assert.ok(!result.stderr.includes("not-a-real-secret"));
    assert.ok(!calls.some((call) => call.method === "DELETE"));
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

test("sync-full requires confirmation and uses v2 rev endpoint, not nodes or state", async () => {
  const { server, calls, url } = await fakeNodeRed();
  try {
    const dir = await mkdtemp(join(tmpdir(), "nodered-admin-test-"));
    const file = join(dir, "flows.json");
    await writeFile(file, JSON.stringify({ rev: "ignored", flows: [] }));
    const result = await run(url, ["sync-full", file]);
    assert.notEqual(result.code, 0);
    assert.match(result.stderr, /sync-full requires explicit confirmation/);
    assert.ok(!calls.some((call) => call.url.startsWith("/nodes")));
    assert.ok(!calls.some((call) => call.url === "/flows/state"));
    assert.ok(!result.stderr.includes("test-token"));
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
