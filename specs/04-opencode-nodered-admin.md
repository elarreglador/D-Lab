# SPEC 04 — OpenCode administra Node-RED con `nodered-admin`

> **Estado:** Implementado en repo y aplicado al cluster; smoke test `POST /auth/token` + `GET /flows` + `POST /auth/revoke` sin imprimir secretos; no se han modificado flujos reales. No hay `git push`.
> **Fecha:** 2026-12-04
> **Depende de:** Node-RED `nodered/node-red:5.0.4`, namespaces `pods` y `opencode`, Service `nodered.pods.svc:1880`, Calico policy-only, OpenCode `ghcr.io/anomalyco/opencode:2.4.2`
> **Objetivo:** Crear la skill OpenCode `nodered-admin` para listar, leer, crear, modificar y borrar **flujos** en Node-RED mediante la Admin HTTP API nativa, con mínimo privilegio, sin acceso Kubernetes, sin `kubectl`, sin leer secretos y sin nueva superficie pública.
> **Fuente de formato skill:** OpenCode V2 `~/.config/opencode/skills/<id>/SKILL.md`.

---

## 1. Contexto actual verificado en D-Lab

### Node-RED

- `files/nodered/nodered.yaml`.
- Namespace `pods`, Deployment `nodered`, 1 réplica, imagen `nodered/node-red:5.0.4`, puerto `1880`.
- `httpAdminRoot: "/"`, `httpNodeRoot: "/"`, `userDir: "/data"`, `flowFile: "flows.json"`.
- `credentialSecret`, `adminAuth`, `logging`, `editorTheme` en `files/nodered/settings.js.tpl`.
- `adminAuth.type: "credentials"`.
- Usuario `elarreglador`, `permissions: "*"`, hash bcrypt `__ADMIN_HASH__`.
- Secret `nodered-settings`, namespace `pods`, clave `settings.js`; no se versiona.
- `scripts/deploy-nodered.sh` exige `NODERED_PASSWORD`, genera hash con `python3-bcrypt`, aplica Secret por stdin, no escribe claves en disco.
- **Problema actual a corregir:** `scripts/deploy-nodered.sh` regenera `CREDENTIAL_SECRET` random en cada ejecución.
- PVC `nodered-data`, `/data`, guarda `flows.json`, `credentials.json`, contexto; no se toca directamente.
- Service `nodered`, `LoadBalancer`, `192.168.1.52:1880`, `externalTrafficPolicy: Local`.
- Service interno `nodered.pods.svc:1880`.
- Ingress `nodered.elarreglador.eu`, TLS, `force-ssl-redirect`, login propio; no se modifica.
- NetworkPolicy `nodered-allow-ingress-nginx`, `files/nodered/networkpolicy.yaml`.
- `nodered` policy permite ingress `ingress-nginx` y LAN `192.168.1.0/24`, egress DNS + Internet; hoy no `opencode`.
- No se toca `httpNodeRoot` ni `httpAdminRoot`; no se toca `httpNodeAuth`; no se crea anonymous.
- `GET /flows/state` y `POST /flows/state` no se usan; runtime state no está concedido.
- `POST /nodes`, `PUT /nodes`, `DELETE /nodes`, `nodes.read`, `nodes.write`, `settings.*`, `context.*`, `diagnostics.*` no están concedidos.

### OpenCode

- Namespace `opencode`, Deployment `opencode`, imagen `ghcr.io/anomalyco/opencode:2.4.2`.
- `automountServiceAccountToken: false`.
- Sin ServiceAccount.
- `readOnlyRootFilesystem: true`, `runAsNonRoot`, `runAsUser/Group 10001`, `allowPrivilegeEscalation: false`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`.
- `/tmp` `emptyDir`; `/home/opencode` PVC; config global read-only.
- `/home/opencode/.config/opencode/opencode.jsonc`.
- `AGENTS.md`, `PROJECTS.md`.
- ConfigMap `opencode-config`.
- `PROJECTS.md` dice hoy que no se puede hablar con otros pods salvo provisioner; **se actualiza al implementar**, añadiendo solo `opencode → nodered.pods.svc:1880`.
- Policy `opencode-allow`, `files/opencode/networkpolicy.yaml`.
- `opencode` egress permite provisioner `provisioner/provisioner:8080`, DNS, Internet 443/80 excluyendo cluster CIDRs; hoy no `pods/nodered`.
- `opencode` no puede K8s API; no `kubectl`, `ssh`, `lxc`, `sudo`, `systemctl`, `docker`, `mount`.
- `*.env` read deny, no `PROVISION_API_TOKEN`, no `kubectl`, `ssh`, `lxc`, `sudo`, `systemctl`, `docker`, `mount`.
- `scripts/deploy-opencode.sh` crea `opencode-auth`, `provisioner-auth`, aplica `pvc/configmap/deployment/service/certificate/ingress/networkpolicy`, `kubectl apply --dry-run=server`, `rollout status`, `sha256` trigger para subPath.
- OpenCode skills: `.opencode/skills`, global `~/.config/opencode/skills`, ID `nodered-admin`, `SKILL.md`, `name`, `description`, `opencode/autoinvoke`, `permissions` `skill`.
- `readOnlyRootFilesystem`, no runtime `npm install`, no `jq`.
- `git push`, commits, `kubectl` no se piden en esta spec.

---

## 2. Decisiones aprobadas

1. **Skill ID:** `nodered-admin`; display name `Node-RED Admin`.
2. **Archivo:** `files/opencode/skills/nodered-admin/SKILL.md`.
3. **Helper recomendado:** `files/opencode/skills/nodered-admin/scripts/nodered-admin.mjs`, Node built-ins `fetch`, sin dependencias.
4. **Mount:** `/home/opencode/.config/opencode/skills/nodered-admin`, read-only.
5. **Skill permission:** `{ "action": "skill", "resource": "nodered-admin", "effect": "allow" }`.
6. **Spec:** `specs/04-opencode-nodered-admin.md`.
7. **Node-RED user:** `opencode`, `permissions: ["flows.read", "flows.write"]`, **no `*`**, no `nodes.*`, no `settings.*`.
8. **Auth:** Node-RED `adminAuth` credentials + `POST /auth/token`, token runtime `Bearer`, `POST /auth/revoke`.
9. **Password secret:** `nodered-agent-auth`, namespace `opencode`, key `NODERED_ADMIN_PASSWORD`.
10. **Node-RED secret:** `nodered-settings`, namespace `pods`, `__OPENCODE_ADMIN_HASH__`; **no raw password** en `nodered-settings`.
11. **No token K8s secret:** no `NODERED_ADMIN_TOKEN`.
12. **URL:** `NODERED_ADMIN_URL=http://nodered.pods.svc:1880`.
13. **Username:** `NODERED_ADMIN_USERNAME=opencode`.
14. **Network:** Calico ambos lados; `pods` `app=nodered`, `opencode` `app=opencode`, TCP `1880`.
15. **Service CIDR no se usa:** policy selecciona pod por Calico; `nodered.pods.svc` resuelve y DNATe kube-proxy; **no `10.96.x.x`**.
16. **No nuevo ingress**, no ServiceAccount, no LAN, no WireGuard, no K8s API, no `provisioner`, no `projects`.
17. **Operaciones granulares** + **`sync-full` opcional** con guardas.
18. **No acción destructiva sin consentimiento explícito.**
19. **`credentialSecret` se preserva**; no se regenera si existe; no se toca `credentials.json`.
20. **No secretos en repo**; `info_sensible/` gitignored; no `set -x`; no `printenv`; no `kubectl get secret -o yaml`.
21. **No `kubectl apply` ni `kubectl` dentro de opencode.**
22. **No `POST /flows/state`, `POST /nodes`, `PUT /nodes`, `DELETE /nodes`.**
23. **No `full`/`reload` por defecto.**
24. **No rollback automático.**
25. **Implementación posterior:** la spec se escribe primero; al implementar se crean Secrets por stdin (no repo), skill read-only, manifests, `nodered-agent-auth`, `nodered-admin-skill`, usuario `opencode`, NetworkPolicies y rollout; no se imprimen secretos ni se `git push`.

---

## 3. Cambios requeridos para implementar

### 3.1 `files/nodered/settings.js.tpl`

Añadir segundo usuario:

```js
adminAuth: {
  type: "credentials",
  users: [
    {
      username: "elarreglador",
      password: "__ADMIN_HASH__",
      permissions: "*"
    },
    {
      username: "opencode",
      password: "__OPENCODE_ADMIN_HASH__",
      permissions: ["flows.read", "flows.write"]
    }
  ]
}
```

Reglas:

- `__OPENCODE_ADMIN_HASH__` es bcrypt rounds `12`.
- `opencode` no tiene `permissions: "*"`, `read`, `write`, `nodes.read`, `nodes.write`, `settings.*`, `context.*`, `default`.
- No añadir `adminAuth.default`.
- No añadir `adminAuth.tokens`.
- No usar `httpAdminAuth` deprecated.
- No desactivar `adminAuth`.
- No cambiar `credentialSecret`.
- `sessionExpiryTime` no es necesario; Node-RED default `604800`; token se revoca al terminar.

### 3.2 `scripts/deploy-nodered.sh`

- Requiere `NODERED_PASSWORD`.
- Añade `NODERED_OPENCODE_PASSWORD`.
- Genera `ADMIN_HASH` y `OPENCODE_ADMIN_HASH`.
- Sustituye `__ADMIN_HASH__` y `__OPENCODE_ADMIN_HASH__`.
- No escribe contraseñas en disco.
- No imprime `NODERED_PASSWORD`, `NODERED_OPENCODE_PASSWORD`, hashes, `CREDENTIAL_SECRET`.
- No `set -x`.
- `kubectl apply -f -`.
- **Preserva `CREDENTIAL_SECRET` si `nodered-settings` existe**; no regenera cada vez.
- Solo genera random si no existe valor previo.
- No toca `/data`, `flows.json`, `credentials.json`, PVC.
- No usa `kubectl exec` para editar `flows.json`.
- No `kubectl drain`, no `kubectl delete pvc`, no `kubectl rollout restart` manual.
- No `git push`.
- Si `kubectl apply --dry-run=server`, no imprimir Secret.
- `kubectl rollout status`.
- `nodered-agent-auth` se crea aparte en `opencode`, no mezclado con `nodered-settings`.
- No se registra `NODERED_OPENCODE_PASSWORD` en `opencode-auth`, `provisioner-auth`, `PROJECTS.md`, `AGENTS.md`, `SKILL.md`, `TODO.md`.
- **No `spec.timezone`.**

Fuente gitignored recomendada:

```text
info_sensible/nodered-agent.env
NODERED_OPENCODE_PASSWORD=<random-larga>
```

No versionar.

### 3.3 `scripts/deploy-opencode.sh`

- Requiere `NODERED_OPENCODE_PASSWORD`, preferentemente desde `info_sensible/nodered-agent.env`.
- Crea/actualiza `nodered-agent-auth` namespace `opencode`, key `NODERED_ADMIN_PASSWORD`, por stdin; no `--from-literal` visible.
- No mezcla con `opencode-auth`.
- No imprime secretos.
- Añade env `NODERED_ADMIN_URL`, `NODERED_ADMIN_USERNAME`, `NODERED_ADMIN_PASSWORD`.
- Monta `nodered-admin` skill read-only.
- Aplica `networkpolicy.yaml`.
- `kubectl apply --dry-run=server`.
- `rollout status`.
- `sha256` trigger para subPath.
- No `kubectl` dentro del pod.
- No K8s API.
- No secretos en ConfigMap.
- `PROJECTS.md` actualiza “no otros pods” para incluir solo `nodered.pods.svc:1880`.

### 3.4 `files/opencode/deployment.yaml`

Añadir en contenedor `opencode`:

```yaml
env:
  - name: NODERED_ADMIN_URL
    value: http://nodered.pods.svc:1880
  - name: NODERED_ADMIN_USERNAME
    value: opencode
  - name: NODERED_ADMIN_PASSWORD
    valueFrom:
      secretKeyRef:
        name: nodered-agent-auth
        key: NODERED_ADMIN_PASSWORD
```

Mantener `automountServiceAccountToken: false`, `readOnlyRootFilesystem`, `/tmp`, no extra permisos.

### 3.5 `files/opencode/configmap.yaml`

- Montar `SKILL.md`.
- Montar `scripts/nodered-admin.mjs` si se usa helper.
- No poner `NODERED_ADMIN_PASSWORD`.
- No poner `NODERED_OPENCODE_PASSWORD`.
- No poner `credentialSecret`.
- No poner `NODERED_ADMIN_TOKEN`.
- No poner `nodered-settings`.
- `PROJECTS.md` actualizar excepción de red.
- No dar al agente `kubectl`.
- `opencode.jsonc` no cambia para secretos.
- `skill` permission `nodered-admin`.

### 3.6 `files/nodered/networkpolicy.yaml`

Añadir ingress:

```yaml
- from:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: opencode
      podSelector:
        matchLabels:
          app: opencode
  ports:
    - protocol: TCP
      port: 1880
```

Mantener ingress `ingress-nginx`, LAN, egress DNS + Internet. No abrir otros puertos. No `ipBlock` amplio. No `pods` → `opencode`.

### 3.7 `files/opencode/networkpolicy.yaml`

Añadir egress:

```yaml
- to:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: pods
      podSelector:
        matchLabels:
          app: nodered
  ports:
    - protocol: TCP
      port: 1880
```

Mantener DNS, provisioner, Internet 443/80 con `except`. No K8s API. No LAN. No WireGuard. No `projects`. No Service IP. **Calico DNAT:** policy sobre pod destino, no `nodered.pods.svc` IP. No `ipBlock` `10.96.0.0/12`. No `ipBlock` `10.244.0.0/16`.

---

## 4. Autenticación Node-RED Admin API

### 4.1 `GET /auth/login`

`GET http://nodered.pods.svc:1880/auth/login` devuelve `type: "credentials"`. No es necesario por la skill, pero útil verificar no anonymous.

### 4.2 `POST /auth/token`

```http
POST /auth/token
Content-Type: application/x-www-form-urlencoded

client_id=node-red-admin&grant_type=password&scope=flows.read%20flows.write&username=opencode&password=<secret>
```

- `client_id=node-red-admin`.
- `grant_type=password`.
- `client_secret` no necesario; Node-RED inserta `not_available`.
- `username=opencode`.
- `password=$NODERED_ADMIN_PASSWORD`.
- `scope=flows.read flows.write`.
- No `scope=*`, porque `opencode` no tiene `*`.
- No `scope=read`, `scope=write`, `scope=*.read`, `scope=*.write`, `scope=""`.
- **Node-RED 5.0.4:** `@node-red/editor-api/lib/auth/strategies.js` llama `permissions.hasPermission(user.permissions, scope)`, `@node-red/editor-api/lib/auth/permissions.js` acepta arrays; `oauth2orize` separa scopes por espacio. La doc pública resume `*|read`, pero el código instalado permite estos scopes concretos. **Verificar con prueba real** sin imprimir token.
- Respuesta `access_token`, `expires_in`, `token_type`. No imprimir `access_token`.
- No refresh token. No persistir token. Token en memoria.
- `Authorization: Bearer <access_token>`.
- `Content-Type: application/json`.
- No `NODERED_ADMIN_TOKEN`.
- Node-RED rate limiting: no retry agresivo; máx. 5 intentos fallidos por usuario en 10 min.

### 4.3 `POST /auth/revoke`

```http
POST /auth/revoke
Content-Type: application/x-www-form-urlencoded
Authorization: Bearer <access_token>

token=<access_token>
```

- `finally revoke`.
- No usar token tras revocar.
- No imprimir `Authorization`.
- No `curl -v`, no `set -x`.
- No token en logs, `/tmp`, repo, PVC, flujos.
- No `GET /settings` para ver auth. `settings.read` no concedido.

---

## 5. Superficie de la skill `nodered-admin`

`SKILL.md` debe explicar cuándo usar y cuándo no, y el helper `nodered-admin.mjs` debe no imprimir secretos.

### 5.1 `SKILL.md`

Frontmatter:

```markdown
---
name: Node-RED Admin
description: Create, read, update and delete Node-RED flows through the internal Node-RED Admin API with least privilege, backup, rev conflict checks and explicit confirmation for destructive changes.
---
```

Contenido obligatorio:

- Crear/modificar/borrar solo si usuario lo pide.
- `list`, `get`, `create`, `update`, `delete`, `sync-full`.
- No `kubectl`, `ssh`, `lxc`, `sudo`, `systemctl`, `docker`, `mount`.
- No K8s API.
- No `info_sensible`, `nodered-settings`, `/data/credentials.json`, `/data/flows.json`, `credentials.json`, `credentialSecret`, `kubeconfig`, `~/.kube`, `OPENCODE_PASSWORD`, `PROVISION_API_TOKEN`.
- No imprimir `NODERED_ADMIN_PASSWORD`, `NODERED_OPENCODE_PASSWORD`, `access_token`, `Authorization`, `credentials`, `password`, `pass`, `token`, `secret`, `apiKey`, `api_key`, `key` de nodos.
- No `printenv`, `env`, `set -x`, `curl -v`, `kubectl get secret`.
- No `POST /nodes`, `PUT /nodes`, `DELETE /nodes`, `POST /flows/state`, `POST /auth/token` público.
- No crear `adminAuth`, `credentialSecret`, `settings.js`, `flows.json` en disco/PVC.
- No editar PVC.
- No usar `kubectl exec`.
- No `kubectl rollout restart` para recargar; usar API.
- No `reload`.
- No `full` sin confirmación.
- No `sync-full` sin confirmación.
- No `delete` sin confirmación explícita.
- No rollback automático.
- No `jq`.
- Node `node scripts/nodered-admin.mjs ...` si está disponible; no instalar npm.
- `/tmp` para backup sanitizado.
- Re-read + verify.
- `rev`.
- `global` caso especial.
- Unknown fields preservados.
- `credentials` no impreso; no inventar.
- `disabled`, `info`, `env`, `wires`, `x`, `y`, `z`, `configs`, `subflows`, `name`, `label`, `id`, `type`.
- `flows.write` puede crear `function`, `exec`, `http in`, `mqtt`, `telegram`, `http request`, `template`, `javascript`, etc. Revisar. No `function`/`exec` sin pedir. No secretos en flujo.
- Node-RED `function`/`exec` efectos reales. Humano confirma.

### 5.2 CLI

```text
node scripts/nodered-admin.mjs list
node scripts/nodered-admin.mjs get <flow-id>
node scripts/nodered-admin.mjs create <flow.json>
node scripts/nodered-admin.mjs update <flow-id> <flow.json>
node scripts/nodered-admin.mjs delete <flow-id>
node scripts/nodered-admin.mjs sync-full <complete-flows.json> [--deployment-type nodes|flows|full]
```

- `list`: `GET /flows`, `Node-RED-API-Version: v2`.
- `get`: `GET /flow/:id`.
- `create`: `POST /flow`, body single flow object, `nodes`, optional `configs`, `label`, `id`, `disabled`, `info`, `env`, unknown fields. No `rev`. No full `POST /flows`.
- `update`: `PUT /flow/:id`, body complete single flow. No JSON Patch. No partial update. `PUT /flow/global` only explicit.
- `delete`: `DELETE /flow/:id`. `global` no.
- `sync-full`: `POST /flows`, v2 `{rev,flows,credentials?}`. Preserve root `credentials`, `global`, subflows, config nodes, unknown fields. No `DELETE /flows`. No full `POST /flows` constructed from partial data.
- `delete global` no.
- `POST /flow` no rev; re-read.
- `PUT /flow/:id` no rev; re-read; concurrency risk.
- `sync-full` `rev`; `409 version_mismatch`; no force.
- Capture `id`, not status only; no depender de `200` vs `204`.
- `Node-RED-Deployment-Type` only `POST /flows`.
- `Node-RED-Deployment-Type` default `nodes`; `flows` optional; `full` explicit; `reload` no default; no `POST /flows` `reload`.
- `Node-RED-API-Version: v2`.
- `Content-Type: application/json`.
- `Authorization`.
- `AbortSignal.timeout`.
- Node `fetch`; no binary truncation; no `wget --post-file`; no `curl`.
- No dependencies.
- `try/finally revoke`.
- `process.exitCode`.
- `GET /flows/state` no.
- No `POST /flows/state`.
- No `POST /nodes`.
- No `GET /nodes`.
- No `GET /settings`.
- No `GET /diagnostics`.
- No `GET /context`.
- No `DELETE /context`.

---

## 6. Operaciones API

### `GET /flows`

```http
GET /flows
Authorization: Bearer <token>
Node-RED-API-Version: v2
```

Respuesta `{"rev":"...","flows":[...]}`. `rev` opaco. Backup base. No print secrets.

### `GET /flow/:id`

`flows.read`. `global` id especial. Single flow object. No `rev`.

### `POST /flow`

`flows.write`. `Content-Type: application/json`. Single flow object; `nodes` min. Runtime assigns id if provided; `z` adjusted; ids unique. Flow started. No `rev`. Re-read. **Node-RED 5.0.4 source returns JSON `{"id":...}`; docs discrepancy no affects verification.**

### `PUT /flow/:id`

`flows.write`. Complete single flow. `PUT /flow/global` `{id:"global",configs:[],subflows:[]}`. Stops existing nodes in flow before restart. No `rev`. Re-read. No JSON Patch. Preserve unknowns. No accidental global.

### `DELETE /flow/:id`

`flows.write`. `204`; `404`. `global` no. Requires explicit confirmation. Backup. Re-read list. Does not delete `credentials.json`, `flows.json`, PVC, secrets.

### `POST /flows`

```http
POST /flows
Authorization: Bearer <token>
Content-Type: application/json
Node-RED-API-Version: v2
Node-RED-Deployment-Type: nodes
```

Body `{"rev":"...","flows":[...]}` optional `credentials`. `rev` current. `409`. No force. `full` stops all; only explicit. `nodes` modified only; `flows` modified flows; `reload` reload storage; no `reload` default. `Node-RED-Deployment-Type` not for `/flow`. `POST /flows` v1 no. `POST /flows` `reload` no body. Re-read.

### Status/errors

- `401` no token/permission; no retry secret guessing.
- `403` not applicable in Node-RED 5.0.4 `needsPermission` returns `401`, but handler still robust.
- `400` invalid body/version/ids.
- `404`.
- `409 version_mismatch`.
- `429` login attempts.
- `5xx`.
- Sanitized error, no `Authorization`, no `credentials`, no token.
- No claim success without re-read.

---

## 7. Guardas obligatorias

1. **Consentimiento.** No create/update/delete sin petición. No borrar “por si acaso”. `delete` confirmación explícita tras resumen. `sync-full` confirmación. `full` confirmación adicional. `reload` confirmación.
2. **Backup.** Antes de `PUT`, `DELETE`, `POST /flows`, `GET /flows` v2, sanitizado `/tmp/nodered-admin-backup-*.json`, no repo, no secretos. No `credentials`, `credentialSecret`, `password`, `token`, `apiKey`, `secret`. No `credentials.json`.
3. **Diff.** Mostrar cambios propuestos. No ocultar `wires`, `disabled`, `global`, subflows, configs, `credentials`, unknown fields.
4. **Rev.** `sync-full` con `rev`. `409` releer. No force silencioso.
5. **Concurrencia.** `PUT` no rev; releer antes/después. `POST /flows` v2 preferible atómico. No concurrencia ciega.
6. **Verificación.** Releer `GET /flow/:id`, `GET /flows`, status sanitizado. No `GET /flows/state`. No afirmar runtime si no se conoce.
7. **Rollback.** No automático. Proponer restaurar backup con confirmación. No `reload`. No `DELETE /flows`. No `POST /nodes`. No K8s.
8. **Preservar.** `rev`, `flows`, `credentials`, `global`, subflows, config nodes, `id`, `type`, `z`, `wires`, `disabled`, `info`, `env`, `name`, `label`, `x`, `y`, unknown fields. No eliminar `credentials`.
9. **No secretos.** No imprimir `access_token`, `NODERED_ADMIN_PASSWORD`, `NODERED_OPENCODE_PASSWORD`, `NODERED_PASSWORD`, `credentialSecret`, `credentials`, `Authorization`, `kubeconfig`, `PROVISION_API_TOKEN`, `OPENCODE_PASSWORD`. No añadir secretos a flujos.
10. **No K8s.** no `kubectl`, no SA, no K8s API.
11. **No runtime mutation extra.** no `POST /flows/state`, no `POST /nodes`, no `PUT /nodes`, no `DELETE /nodes`, no `settings`, no `context`, no `adminAuth`, no `credentialSecret`.
12. **No full por defecto.** `full` reinicia todos; `reload` no.
13. **Honestidad.** no inventar `rev`, `id`, `label`, `nodes`, `credentials`, `label`; si no se verifica, decir.

---

## 8. `credentialSecret` y credenciales Node-RED

- Node-RED `credentialSecret` cifra `credentials.json` en `/data`.
- Secret `nodered-settings` contiene `credentialSecret`. No se imprime. No se versiona.
- **Preservar** `credentialSecret`. No regenerar con `deploy-nodered.sh`.
- No leer `/data/credentials.json`. No imprimir. No modificar. No borrar.
- `POST /flows` optional `credentials` no se inventa. No `GET /nodes`. No `GET /settings`.
- No imprimir `credentials` por nodo.
- `credentials.json` no es backup sanitizado.
- `POST /flow` `credentials` por nodo no imprimir.
- `POST /flows` `credentials` separado `$` no imprimir.
- No añadir `NODERED_ADMIN_PASSWORD` ni `NODERED_OPENCODE_PASSWORD` a Node-RED `function` ni `http request`.
- `credentialSecret` no viaja por Admin API.

---

## 9. Skill format y montaje

```text
files/opencode/skills/nodered-admin/
├── SKILL.md
└── scripts/
    └── nodered-admin.mjs
```

`SKILL.md`, `name`, `description`. No secretos. No `metadata.opencode/autoinvoke` salvo que no se quiera autoadvertir. ID `nodered-admin`. Read-only. No instalar. No `jq`. No `curl` requerido. `node`. `/tmp`. `readOnlyRootFilesystem`. ConfigMap read-only. `subPath`. `sha256`. `deploy-opencode.sh`.

---

## 10. No permitido

- `kubectl`, `ssh`, `lxc`, `sudo`, `systemctl`, `docker`, `mount`, `kubeconfig`, `~/.kube`.
- K8s API, ServiceAccount.
- `POST /nodes`, `PUT /nodes`, `DELETE /nodes`.
- `nodes.read`, `nodes.write`.
- `settings.*`, `context.*`, `diagnostics.*`.
- `adminAuth.default`, anonymous, `permissions:"*"` para `opencode`.
- `NODERED_ADMIN_TOKEN`.
- `credentialSecret` print.
- `credentials` print.
- `kubectl get secret`.
- `kubectl exec`.
- `kubectl apply` dentro opencode.
- editar `flows.json`, `credentials.json`, PVC.
- `POST /flows/state`.
- `reload` por defecto.
- `full` por defecto.
- `sync-full` sin confirmación.
- `DELETE` sin confirmación.
- rollback automático.
- `POST /flows` parcial.
- `PUT /flow` partial patch.
- `DELETE /flow/global`.
- `POST /flow` con ids duplicados.
- `rev` force.
- `git push`, commit sin petición.
- `kubectl drain`.
- `spec.timezone`.
- `kubectl delete pvc`.
- `kubectl rollout restart`.
- `set -x`.
- `printenv`.
- `curl -v`.
- `wget --post-file`.
- runtime `npm install`.
- secretos en repo, logs, `TODO`, docs, `SKILL.md`, `PROJECTS.md`, `opencode.jsonc`, `AGENTS.md`, flujos.
- `kubectl apply` público ingress.

---

## 11. Validación y verificación

No hay CI/build/test en D-Lab. Validar documental y `kubectl apply --dry-run=server` al implementar. No afirmar `verificado` hasta probar cluster real. No imprimir secretos. No ejecutar `kubectl` dentro opencode.

```bash
# manifests
cat files/nodered/nodered.yaml | ssh server "kubectl apply --dry-run=server -f -"
cat files/nodered/networkpolicy.yaml | ssh server "kubectl apply --dry-run=server -f -"
cat files/opencode/networkpolicy.yaml | ssh server "kubectl apply --dry-run=server -f -"
cat files/opencode/configmap.yaml | ssh server "kubectl apply --dry-run=server -f -"
cat files/opencode/deployment.yaml | ssh server "kubectl apply --dry-run=server -f -"

# no secretos
ssh server "kubectl -n opencode get secret nodered-agent-auth -o name"
ssh server "kubectl -n pods get secret nodered-settings -o name"
ssh server "kubectl -n pods get pods; kubectl -n opencode get pods; kubectl -n pods get pvc"
ssh server "kubectl -n pods rollout status deployment/nodered --timeout=300s"
ssh server "kubectl -n opencode rollout status deploy/opencode --timeout=300s"

# Node-RED login no imprimir token
curl -s -o /dev/null -w '%{http_code}' https://nodered.elarreglador.eu/
```

Spec documental validation no cluster:

```bash
git diff --check
grep -n '^# SPEC 04' specs/04-opencode-nodered-admin.md
test -s specs/04-opencode-nodered-admin.md
git status --short
```

No `git diff` con secretos. No `kubectl get secret -o yaml`. No `curl` con `Authorization` a stdout. No `set -x`.

### Criterios de aceptación

- [ ] `specs/04-opencode-nodered-admin.md` existe, español, no secretos, `git diff --check` OK.
- [ ] `nodered-admin` `SKILL.md`, ID, `name`, `description`, no secrets.
- [ ] `nodered-admin.mjs` sin dependencias, no imprime token, `revoke`, no K8s.
- [ ] Node-RED `opencode` `flows.read`+`flows.write`, no `*`, no `nodes.*`.
- [ ] `__OPENCODE_ADMIN_HASH__` bcrypt.
- [ ] `nodered-agent-auth` Secret, no repo.
- [ ] env `NODERED_ADMIN_URL/USERNAME/PASSWORD`.
- [ ] `POST /auth/token`, `client_id=node-red-admin`, `grant_type=password`, `scope=flows.read flows.write`.
- [ ] `POST /auth/revoke`.
- [ ] `GET /flows` v2 `rev`.
- [ ] `GET /flow/:id`, `POST /flow`, `PUT /flow/:id`, `DELETE /flow/:id`.
- [ ] `POST /flows` v2 `rev`, `Node-RED-Deployment-Type`, `sync-full`, confirmación, backup.
- [ ] `PUT` no rev; re-read; `409`.
- [ ] `global`, subflows, configs, `credentials`, unknown fields preservados.
- [ ] no `nodes.*`, no `POST /nodes`, no `POST /flows/state`.
- [ ] no `kubectl`, no K8s API, no SA.
- [ ] NetworkPolicy ambos lados `pods/nodered`, `opencode`, `1880`, no extras.
- [ ] `credentialSecret` preservado, no `credentials.json`, no print.
- [ ] `kubectl apply --dry-run=server`.
- [ ] `git diff --check`.
- [ ] `git status` sin secretos.
- [ ] `TODO.md` actualizado.
- [ ] docs actualizados.
- [ ] no `git push`.
- [ ] no implementar nada solo por crear esta spec.

---

## 12. `TODO.md`

En `Features`, añadir `- [ ] **OpenCode administra flujos de Node-RED (SPEC 04, `nodered-admin`)**: ...specs/04-opencode-nodered-admin.md...`. No marcar implementado. No secretos.
No `git push`. Commit del spec `Crea spec para skill nodered-admin`.

---

## 13. Notas formativas

- Admin API cambia configuración; `httpNodeRoot` no es Admin API.
- Least privilege: `flows.read`+`flows.write`.
- Calico + DNAT: ambos pods, podSelector.
- `rev` concurrencia.
- `credentialSecret` + `credentials.json`.
- `flows.write` puede tener efectos reales.
- `readOnlyRootFilesystem`, `automountServiceAccountToken:false`, no K8s.
- OpenCode skill `SKILL.md`, no secretos.
