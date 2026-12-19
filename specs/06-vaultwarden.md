# SPEC 06 — Vaultwarden (gestor de claves)

Fecha: 2026-12-18
Estado: desplegado y accesible; cuenta personal, organización y colecciones creadas (`verificado 2026-12-18`). 2FA descartado por decisión del Señor. Cuenta limitada del agente pendiente de SMTP.

## Resumen

Servidor compatible con Bitwarden para claves personales y para una cuenta
limitada del agente (colección de automatización).

- URL: `https://vault.elarreglador.eu` (Ingress nginx + Certificate
  `letsencrypt-http`).
- Namespace: `vaultwarden`.
- Imagen: `vaultwarden/server:1.37.5`.
- Datos: PVC `vaultwarden-data` 5Gi en `nfs-storage-v4` (SQLite + adjuntos +
  claves RSA).
- Backups: PVC `vaultwarden-backup` 5Gi; CronJob `vaultwarden-backup`
  `30 3 * * *` con retención de 7 copias.
- Copia consistente con la API de backup de SQLite; el resto del estado
  (adjuntos, configuración, claves RSA) en `data-files.tgz`, excluyendo
  `db.sqlite3-wal` y `db.sqlite3-shm`.
- `verificado 2026-12-18`: `pragma integrity_check` → `ok` sobre la copia.

## Configuración

- `SIGNUPS_ALLOWED=false`, `INVITATIONS_ALLOWED=false`.
- `WEBSOCKET_ENABLED=false` (los clientes sincronizan al abrir/refrescar).
- `ROCKET_PORT=8080` (no-root no puede escuchar en el 80).
- Contenedor no-root `10001`, `readOnlyRootFilesystem`, `drop ALL`, seccomp
  `RuntimeDefault`.
- NetworkPolicy: ingress solo desde `ingress-nginx`; egress solo DNS.
- `ADMIN_TOKEN` en el Secret `vaultwarden-auth`, generado en
  `info_sensible/vaultwarden.env` (600, gitignored). Nunca se imprime.
- Panel de administración: `/admin`.

## Primera cuenta (procedimiento)

Ya existe la cuenta personal (`dlab.cluster@gmail.com`), la organización `d-lab` y 2 colecciones. El procedimiento queda documentado para una cuenta futura.

El registro está cerrado. Para crear otra cuenta personal:

```bash
ssh server "kubectl -n vaultwarden set env deploy/vaultwarden SIGNUPS_ALLOWED=true"
# Abrir https://vault.elarreglador.eu, registrar la cuenta y guardar la clave maestra.
ssh server "kubectl -n vaultwarden set env deploy/vaultwarden SIGNUPS_ALLOWED=false"
```

Después: crear la organización `d-lab` y la colección `automatizacion`, invitar
a la cuenta del agente y darle acceso solo a esa colección. La contraseña
maestra del agente se guarda como Secret del pod de OpenCode.

Cuenta del agente: `dlab.cluster+agente@gmail.com` (alias plus de la cuenta principal, no un Gmail distinto), creada `2026-12-18`; su contraseña maestra está en `info_sensible/vaultwarden-agent.env` (600) y en el Secret `vaultwarden-agent` del namespace `opencode`. Pertenencia **confirmada** (`status 2`, `verificado 2026-12-19`) y acceso de escritura a 1 colección (`read_only=0`). Cliente `bw` en instalación en el pod.

## 2FA

Descartado por decisión del Señor (2026-12-18). Consecuencia: la contraseña maestra es la única defensa, así que debe ser larga, única y no reutilizada.

## SMTP

Configurado con Gmail: `smtp.gmail.com:587`, STARTTLS, remitente
`dlab.cluster@gmail.com` y contraseña de aplicación. Las claves viven en
`info_sensible/vaultwarden.env` y en el Secret `vaultwarden-smtp` (7 claves,
`envFrom` opcional en el Deployment). `verificado 2026-12-18`: STARTTLS desde el
pod OK y correo de prueba aceptado por Gmail. Tras cambiar las claves hay que
reiniciar el Deployment (`kubectl -n vaultwarden rollout restart deploy/vaultwarden`).

## Cliente del agente

- Skill `vaultwarden` en el pod de OpenCode (`files/opencode/skills/vaultwarden/`),
  montada por el ConfigMap `vaultwarden-skill`; las credenciales de la cuenta
  limitada llegan por `envFrom` del Secret `vaultwarden-agent`.
- CLI `bw` en el PVC del pod (`@bitwarden/cli-dlab`) con lanzador
  `.toolchain/bin/bw`. Instalación en curso al escribir esto; verificación
  operativa pendiente.

## Backup y restauración

- Job manual: `kubectl -n vaultwarden create job --from=cronjob/vaultwarden-backup <nombre>`.
- Restauración: detener Vaultwarden (`scale --replicas=0`), copiar
  `db.sqlite3` y extraer `data-files.tgz` en el PVC de datos, arrancar de nuevo.
- La copia vive en el mismo Gluster que los datos; no protege de la pérdida
  total del clúster. Exportar cifrado periódico a `info_sensible/`.
- `verificado 2026-12-18` con datos reales: la copia más reciente abre con
  `pragma integrity_check` → `ok`, 1 usuario y 1 organización.

## Pendiente

- Cuenta limitada del agente: creada; falta invitarla a `automatizacion` y
  aceptar la invitación, además del cliente `bw`/web en el pod.
- Registrar el cliente en G9 (pendiente por decisión del Señor).
