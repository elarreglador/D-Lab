---
name: Node-RED Admin
description: Create, read, update and delete Node-RED flows through the internal Node-RED Admin API with least privilege, backup, rev conflict checks and explicit confirmation for destructive changes.
---

# Node-RED Admin

Usa esta skill cuando se pida listar, leer, crear, modificar, borrar o sincronizar **flujos** de Node-RED. No uses `kubectl`, `ssh`, `lxc`, `sudo`, `systemctl`, `docker`, `mount`, Kubernetes API, `kubeconfig`, `~/.kube`, `info_sensible`, `nodered-settings`, `/data/flows.json`, `/data/credentials.json`, `credentials.json`, `credentialSecret`, `OPENCODE_PASSWORD`, `PROVISION_API_TOKEN`, `NODERED_OPENCODE_PASSWORD`, `NODERED_ADMIN_TOKEN` ni `jq`.

## Entorno

- `NODERED_ADMIN_URL`, por defecto `http://nodered.pods.svc:1880`.
- `NODERED_ADMIN_USERNAME`, por defecto `opencode`.
- `NODERED_ADMIN_PASSWORD`, inyectada por Secret; no la imprimas, no la copies, no la guardes, no la incluyas en flujos, logs, `SKILL.md`, `PROJECTS.md`, `opencode.jsonc`, `AGENTS.md`, `TODO.md`, commits ni backups.
- No `kubectl`. No Kubernetes. No leer Secrets. No `set -x`. No `printenv`. No `curl -v`. No `wget --post-file`. No runtime `npm install`. No `POST /nodes`, `PUT /nodes`, `DELETE /nodes`. No `POST /flows/state`. No `settings.*`, `context.*`, `diagnostics.*`, `adminAuth`, `credentialSecret`.

## Ejecución en el pod OpenCode

**Este pod dispone de `node`, `python`, `jq`, `curl`, `nc`, `wget`, `socat`, etc. persistentes en `/home/opencode/.local/tools` sobre PVC.** Puedes usar `node scripts/nodered-admin.mjs ...`, `curl`, `wget`, `nc` o la herramienta **`execute` Code Mode** con `fetch`, sin `kubectl`, sin Kubernetes. `wget` BusyBox no soporta `PUT`/`DELETE`; usa `nodered-admin.mjs`, `curl`, `nc`, `socat` o `execute`.  
Lee `process.env.NODERED_ADMIN_URL`, `NODERED_ADMIN_USERNAME`, `NODERED_ADMIN_PASSWORD`. No imprimas `process.env`. No `set-x`. `POST /auth/token`, operar, `POST /auth/revoke` en `finally`. No output `access_token`. No `GET /flows/state`. No `POST /nodes`. `Node-RED-API-Version: v2`.  
Si existe `scripts/nodered-admin.mjs`, **ejecútalo con `node`**; no hace falta `execute`, `curl`, `wget`, `python`, `nc` ni `jq`. `wget` BusyBox no sirve para `PUT`/`DELETE`; `curl`, `nc`, `socat`, `nodered-admin.mjs` sí. No `kubectl exec` para saltarte la skill; la skill no usa Kubernetes.  

CLI Node 24: `node scripts/nodered-admin.mjs list`, `get`, `create`, `update`, `delete --yes`, `sync-full --yes`. El helper `nodered-admin.mjs` no tiene dependencias, obtiene/revoca token, sanitiza salida, backup sanitizado `/tmp`, relee/verifica. No inventes `rev`, `id`, `label`, `nodes`, `credentials`.

## Permisos y API

- Usuario `opencode`, `flows.read` + `flows.write`, no `*`, no `nodes.*`.
- `POST /auth/token`, `client_id=node-red-admin`, `grant_type=password`, `scope=flows.read flows.write`, `Content-Type: application/x-www-form-urlencoded`.
- `Authorization: Bearer <access_token>`, no imprimir `access_token` ni `Authorization`.
- `POST /auth/revoke`, `token=<access_token>`, `Authorization: Bearer`, `Content-Type: application/x-www-form-urlencoded`.
- `GET /flows`, `Node-RED-API-Version: v2`, `rev`, `flows`.
- `GET /flow/:id`.
- `POST /flow`, `Content-Type: application/json`, single flow object, `nodes`, optional `configs`, `label`, `id`, `disabled`, `info`, `env`, unknown fields. No `rev`.
- `PUT /flow/:id`, complete single flow object, no JSON Patch, no partial update. No `rev`. `PUT /flow/global` only explicit.
- `DELETE /flow/:id`, no `global`.
- `POST /flows`, `Node-RED-API-Version: v2`, `{rev,flows,credentials?}`, `Node-RED-Deployment-Type`, `nodes` default, `flows` optional, `full` explicit, no `reload`. `rev` current; `409 version_mismatch`, no force. No partial full sync. No `POST /flows` `reload`.
- No `GET /flows/state`, no `POST /flows/state`, no `GET /nodes`, no `POST /nodes`, no `PUT /nodes`, no `DELETE /nodes`.
- No `GET /settings`, no `GET /diagnostics`, no `GET /context`, no `DELETE /context`, no `POST /auth/token` output, no `credentials` output.

## Seguridad operativa

1. **Consentimiento:** no create/update/delete sin petición. `delete` requiere `--yes` tras confirmación explícita. `sync-full` requiere `--yes`. `full` confirmación adicional. No `DELETE` sin confirmación.
2. **Backup:** antes de `PUT`, `DELETE`, `POST /flows`, hacer `GET /flows` v2 y backup sanitizado `/tmp/nodered-admin-backup-*.json`, no repo, no `credentials`, no `credentialSecret`, no `password`, `token`, `apiKey`, `secret`, no `credentials.json`.
3. **Diff:** mostrar cambios propuestos. No ocultar `wires`, `disabled`, `global`, subflows, configs, `credentials`, unknown fields. No borrar `credentials` accidentalmente. No inventar `credentials`.
4. **Rev:** `sync-full` con `rev` actual; `409` releer; no `rev` force silencioso.
5. **Concurrencia:** `PUT /flow/:id` no `rev`; releer antes/después; `POST /flows` v2 preferible atómico. No concurrencia ciega.
6. **Verificación:** releer `GET /flow/:id`, `GET /flows`, status sanitizado. No `GET /flows/state`. No afirmar éxito solo por status. No afirmar rollback automático.
7. **Rollback:** no automático. Proponer restaurar backup con confirmación. No `DELETE /flows`, no `reload`, no K8s, no `POST /nodes`.
8. **Preservar:** `rev`, `flows`, `credentials`, `global`, subflows, config nodes, `id`, `type`, `z`, `wires`, `disabled`, `info`, `env`, `name`, `label`, `x`, `y`, unknown fields. No eliminar `credentials`. No `PUT` partial. No `POST /flows` parcial. No `POST /flow` con ids duplicados.
9. **No secretos:** no imprimir `access_token`, `NODERED_ADMIN_PASSWORD`, `NODERED_OPENCODE_PASSWORD`, `NODERED_PASSWORD`, `credentialSecret`, `credentials`, `Authorization`, `kubeconfig`, `PROVISION_API_TOKEN`, `OPENCODE_PASSWORD`. No añadir secretos a flujos. No `kubectl get secret`. No `credentials.json`. No `set-x`. No `printenv`. No `curl -v`.
10. **`flows.write` no es inocuo:** puede crear `function`, `exec`, `http in`, `mqtt`, `telegram`, `http request`, `template`, `javascript`, `disabled`, etc. Efectos reales. No `function`/`exec` sin pedir. No secretos en flujo. `flows.write` no implica `nodes.write`.
11. **`credentialSecret`:** Node-RED cifra `credentials.json`; preservar; no leer/imprimir/modificar/borrar `credentials.json`, `nodered-settings`, `credentialSecret`. `POST /flows` `credentials` opcional no se inventa. `POST /flow` `credentials` por nodo no imprimir.
12. **Honestidad:** no `reload`, no `full` por defecto, no `sync-full` sin confirmación, no `rev` force, no rollback automático, no `kubectl`, no K8s. Si no se verifica, decir.

## `global`

`GET /flow/global`, `PUT /flow/global` `{id:"global",configs:[],subflows:[]}`; preservar `global`, subflows, config nodes. `PUT /flow/global` no crear pestaña. No `DELETE /flow/global`, no `POST /flow/global`.

## Notas

- `POST /flow` `id`, si se proporciona, se reemplaza por runtime; `z` se actualiza; ids únicos.
- Node-RED 5.0.4 `@node-red/editor-api/lib/admin/flow.js` devuelve JSON `{"id":...}` aunque docs digan 204; no depender de status, releer.
- `Node-RED-Deployment-Type` sólo `POST /flows`; no para `/flow`. `full` reinicia todos; no por defecto. `nodes`/`flows`. `reload` no. `Node-RED-API-Version: v2`.
- `POST /auth/token` rate limiting; no retry agresivo. `access_token` no persistente; no refresh. `POST /auth/revoke`.
