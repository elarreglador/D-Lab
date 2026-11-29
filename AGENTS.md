# AGENTS.md — D-Lab

Vault Obsidian + scripts de despliegue K8s sobre LXC. **No hay código de app ni build/test/lint/CI ni `opencode.json`**. Documentación es el artefacto. Idioma: docs/commits en español, identificadores/scripts en inglés.

## Convenciones

- Commits en pretérito ("Despliega X", "Corrige Y"), descriptivos.
- Afirmaciones verificadas: `(verificado YYYY-MM-DD)` + comando exacto (p. ej. `curl -s -o /dev/null -w '%{http_code}' https://elarreglador.eu` → 200).
- `TODO.md` es el checklist vivo (Features / Fix / Tareas finalizadas).

## Secretos — regla crítica

- `info_sensible/` y `.worktrees/` están en `.gitignore`; nunca versionar.
- Credenciales fuera del repo: Grafana `elarreglador` (`scripts/grafana-user.sh` + `info_sensible/grafana-user.env`) y `admin` (Secret `kube-prometheus-stack-grafana` en `monitoring`); WireGuard en `~/server/wireguard/`; `values-monitoring.yaml` ya no existe en los masters.
- Scripts reciben claves por env (`NODERED_PASSWORD`, `MARIADB_ROOT_PASSWORD`, `MARIADB_PASSWORD`, `AMULE_WEB_PWD`/`AMULE_EC_PWD`, `TELEGRAM_BOT_TOKEN`) y crean Secrets por stdin (`kubectl apply -f -`) — nunca escribir claves en disco/repo.
- `files/wg0-client-*.conf` son plantillas con placeholders.

## Arquitectura (resumen)

| Host | Rol | IP LAN | IP WG | Notas |
|------|-----|--------|-------|-------|
| DV0 | VM IONOS: jumpbox, VPN, nginx stream | — | 10.8.0.1 | 394 MiB RAM; snapd inestable → `~/.local/bin/lxc` (`/snap/lxd/*/bin/lxc`) |
| D1 | OptiPlex 3050: k8s-master-1 (.21) + k8s-worker-1 (.31) | 192.168.1.11 | 10.8.0.11 | NVMe 238G + HDD 465G |
| D2 | OptiPlex 3050: k8s-master-2 (.22) + k8s-worker-2 (.32) | 192.168.1.12 | 10.8.0.12 | idem D1 |
| D3/D4 | OptiPlex 3040 **en incorporación** (Sep 2026) | 192.168.1.13/.14 | 10.8.0.13/.14 | 1×HDD 500G (8G swap + 50G `/` + resto PVC 400G); VGA requiere `nomodeset` en GRUB |
| G9 | Portátil cliente WG | 192.168.1.102 | 10.8.0.100 | split-tunnel |

- SSH **puerto 9622** (alias `D1`/`D2`/`server` en `~/.ssh/config`). Acceso externo solo vía DV0 WireGuard (`10.8.0.0/24`).
- CNI: **Flannel overlay + Calico policy-only** (`files/calico-policy-only.yaml` v3.32.1, fix `get clusterinformations`).
- Almacenamiento: **GlusterFS replica 2 + NFS-Ganesha + VIP `192.168.1.30` (Keepalived)** en workers. PVC `media-data` 400Gi. StorageClasses: `nfs-storage` (v3, sin locks) para `nodered-data`; `nfs-storage-v4` (v4, locks) para `media-data`/`mariadb-data`/`qbittorrent-config`/`amule-config`; `local-static` (hostPath `/srv/k8s-local/jellyfin`) para `jellyfin-config-local` (paracaídas; ver `incidentes/20260906_jellyfin-lentitud.md`). IA retirada 2026-11-16: eliminados `ollama-models` (20Gi) y `docs-cache` (1Gi).
- Red LAN: **MetalLB `192.168.1.50-.64`** (`files/metallb/config-dlab.yaml`). Asimétrico: cada host no alcanza las LB-IPs de sus propios LXC.

## Cómo se despliega

- **Ejecutar desde la raíz del repo** — los scripts calculan `BASE` relativo y hacen `ssh "$KUBECTL_HOST"` (default `server`, override `KUBECTL_HOST=...`). No se necesita `kubectl` local.
- Patrones: `cat files/.../*.yaml | ssh "$KUBECTL_HOST" "kubectl apply -f -"` o Scripts `scripts/deploy-*.sh` (`deploy-landing.sh`, `deploy-multimedia.sh`, `deploy-nodered.sh`, `deploy-mariadb.sh`, `deploy-sdr.sh`, `deploy-telegram-bot.sh`, `deploy-adguard.sh`). IA retirada 2026-11-16: eliminados `deploy-ollama.sh` y `deploy-cluster-ai.sh`.
- `deploy-landing.sh`: `files/landing/` → ConfigMap `landing-html` en `binaryData` base64 (fuentes `.woff2` en raíz; ConfigMap no admite `/`). Guard etcd ~1,5 MiB/objeto: avisa desde ~0,9 MiB, aborta ~1,35 MiB. **Obligatorio `kubectl apply --server-side`** (client-side duplica contenido en `last-applied` → tope 256 KiB y falla).
- `deploy-multimedia.sh`: idempotente; crea dir hostPath `/srv/k8s-local/jellyfin` en workers + `init-media-dirs` (symlinks `/data/torrents|amule → /data/media`) + garantiza `Secret jellyfin-apikey` + Job `jellyfin-ensure-apikey` (sqlite); despliega `qbittorrent`/`jellyfin`/`amule` + ingress/cert + `CronJob amule-music-organizer` (audio, `*/29`), `amule-inbox-router` (vídeo, `*/10`), `jellyfin-auto-scan` (horario) y `jellyfin-db-backup` (lun/jue 03:00).
- Verificación manual (sin tests automatizados): `ssh server "kubectl get nodes; kubectl get pods -A; kubectl get pvc -A"` + `curl -s -o /dev/null -w '%{http_code}' https://elarreglador.eu` (→200) / `grafana` / `nodered` / `jellyfin`. Almacenamiento: `gluster volume status vol-storage` + `showmount -e localhost | grep /vol-storage`.
- Arranque/parada controlados: **`scripts/D-lab_stop.sh` y `D-lab_start.sh`** se ejecutan **en local** vía SSH (`D1`/`D2`/`server`), no dentro de contenedores. Orden: workers primero, `k8s-master-1` el último; arranque verifica `wg-quick@wg0 active` → LXD → contenedores → `kubectl get --raw=/readyz` (quorum etcd 2/2) → nodos Ready → almacenamiento → workloads → `curl` públicos. **No usar `kubectl drain`** (PDBs `minAvailable:1` en réplica 1 lo bloquean).

## OpenCode remoto (acceso y emparejamiento)

- Servicio en el namespace `opencode`: `https://opencode.elarreglador.eu`, Basic auth usuario **`opencode`**, contraseña en `info_sensible/opencode.env` (600, gitignored). **Sin cuenta Console**: se usan los modelos free (`verificado 2026-11-28`, `curl -s -o /dev/null -w '%{http_code}' -u opencode:<pwd> https://opencode.elarreglador.eu/api/info` → 200; `GET /api/credential` vacío). Workspace del agente: `/home/opencode` en el PVC `opencode-data` (10Gi `nfs-storage-v4`), con `workingDir` fijado en el Deployment; los chats viven en la BD del pod, no en el navegador.
- **Recursos del pod** (`verificado 2026-11-29`): contenedor `opencode` requests 500m/512Mi, limits **2 CPU/3Gi** (subido de 1Gi tras 11 `OOMKilled`/137 compilando Flutter); `playwright-mcp` 300m/512Mi → 1500m/2Gi. El SDK de Flutter está en `/home/opencode/SDK/flutter/bin/flutter` (PVC), no en la imagen. Cada reinicio de pod avisa por Telegram vía la regla `PodRestarted`. Detalle en `03-Aplicaciones.md#opencode-remoto-sandbox-de-proyectos`.

- **Nuevo dispositivo o navegador** → pantalla «Conectarse a un servidor»: hay que generar un enlace de emparejamiento. Autoservicio, desde la raíz del repo: `set -a; . info_sensible/opencode.env; set +a; CODE=$(curl -s -u "opencode:$OPENCODE_PASSWORD" -X POST https://opencode.elarreglador.eu/api/pair | jq -r .code); echo "https://opencode.elarreglador.eu/auth/connect/$CODE"`. El código es de **un solo uso y caduca en 300 s**; la cookie de sesión dura **30 días**. Rotar `OPENCODE_PASSWORD` cierra todas las sesiones (navegador, móvil y CLI).
- Sin el fichero local: `ssh server "kubectl -n opencode exec deploy/opencode -c opencode -- opencode --server http://127.0.0.1:4096 pair"`. Con el CLI local: `OPENCODE_PASSWORD=<pwd> opencode --server https://opencode.elarreglador.eu pair` (la salida puede traer una IP interna; quedarse solo con el código y construir la URL pública).
- Cliente Android oficial: paquete **`ai.opencode.mobilecode`**, desarrollador **Anomaly Innovations, Inc.** (`https://play.google.com/store/apps/details?id=ai.opencode.mobilecode`). Es un **mando a distancia** del servidor, no crea cuenta propia: conecta por enlace/QR o dirección del servidor + contraseña. En Play Store hay homónimos; verificar el `id` y el desarrollador. iPhone: TestFlight desde `https://opencode.ai/mobile`. **Gotcha MCP/Android 15**: el portapapeles escrito por ADB no es visible para la app; usar «Introducir un servidor manualmente» y poner el enlace `/auth/connect/<code>` en el campo **URL del servidor** (usuario `opencode`, contraseña innecesaria con el enlace). El teclado tapa «Conectar»: cerrarlo con `BACK` antes de pulsar. Verificado 2026-11-28: la app mostró «Recientes» y abrió la sesión «Greeting».
- **Aprovisionamiento** (`verificado 2026-11-28`): el agente NO crea pods directamente; usa el MCP `provisioner` (`http://10.108.0.50:8080/mcp`, token `PROVISION_API_TOKEN` desde `info_sensible/provisioner.env`) con herramientas `project_create|list|status|logs|delete`. API en namespace `provisioner`, workloads en `projects` (cuota 4 CPU/8Gi/20 pods), contrato y rangos IP en `PROJECTS.md` (montado read-only y cargado vía `instructions`). Despliegue: `./scripts/deploy-provisioner.sh` y luego `./scripts/deploy-opencode.sh`. **Gotchas**: las NetworkPolicy se evalúan tras el DNAT de kube-proxy (seleccionar pods/endpoints reales, no ClusterIP); cert-manager HTTP-01 necesita el puerto 8089 del solver en `projects`; nginx no-root escucha 8080 con `emptyDir` en `/var/cache/nginx` y `/var/run`; el tarball de una web se entrega en el ConfigMap `<nombre>-web` y se descomprime en local (sin `provisioner-auth` en `projects` ni egress al API), y `api.py`/`PROJECTS.md` se montan con `subPath` así que los scripts parchean un `sha256` para forzar el rollout al cambiar. Detalle en `03-Aplicaciones.md#api-de-aprovisionamiento-de-proyectos-provisioner`.
- `opencode mcp list` **dentro** del pod sin `--server` falla con `EACCES` en `service.json`; usar `opencode --server http://127.0.0.1:4096 mcp list`. Detalle y manifiestos: `03-Aplicaciones.md#opencode-remoto-sandbox-de-proyectos`, `files/opencode/`, `scripts/deploy-opencode.sh`.

## Documentación — fuentes de verdad

- **`README-TECH.md`** — guía técnica por fases, estado autoritativo (incluye troubleshooting K8s-en-LXC: `/dev/kmsg` → `/dev/console`, `mount -o remount,rw /proc/sys`, `security.nesting/privileged`, `failSwapOn:false`).
- **`03-Aplicaciones.md`** — inventario autoritativo de workloads/imágenes/storage/exposición (sin credenciales).
- `04-Operaciones.md` — procedimiento apagado/arranque + matriz de riesgos.
- `README.md` — vista divulgativa; `00-Requisitos.md`/`01-Network.md`/`02-vm.md`/`Hardware.md` — capas históricas (describen cluster inicial 2 contenedores; cruzar con README-TECH.md).
- `incidentes/` — postmortems con estructura fija (fecha, equipos, causa, solución, verificación `verificado YYYY-MM-DD`, lecciones). `files/` — manifiestos K8s; `scripts/` — despliegues.

## Gotchas operacionales

- **etcd 2 miembros = quorum 2/2**: caído un master → API sin escritura. Backups `files/backup-etcd.sh`/`backup-mariadb.sh` cron `02:00`/`03:00` en ambos masters (`/backup/etcd|mariadb/`); verificar `find /backup -mmin -1440 | wc -l` antes de parar.
- **Race GlusterFS↔NFS-Ganesha**: `nfs-ganesha` puede quedar `active` sin export (`showmount -e` vacío, log `Could not create export`). `D-lab_start.sh` lo detecta y hace `systemctl restart nfs-ganesha`; manual: `lxc exec k8s-worker-1 -- systemctl restart nfs-ganesha`.
- **Grafana efímero**: `persistence.enabled:false` + public dashboard efímero. Tras recrear pod, re-ejecutar `scripts/grafana-user.sh` y `scripts/ensure-public-dashboard.sh` (guarda URL en `info_sensible/public-dashboard.env`, usada por `deploy-landing.sh` para `__PUBLIC_DASHBOARD_URL__`; en Grafana 13 ruta es `/public-dashboards/<token>`, no `/public/dashboards/`).
- **PDB `minAvailable:1` en réplica única**: bloquea `drain`; parada graceful de LXC (`lxc stop --timeout 120`) hace SIGTERM limpio y desmonta NFS.
- **Calico token CNI** (`verificado 2026-09-06`, re-validado y rotado de nuevo `2026-10-01`): `calico-cni-plugin` usa Secret legacy `calico-cni-plugin-token` sin `exp`/`iat`; si `FailedCreatePodSandBox Unauthorized`, verificar `cat /etc/cni/net.d/calico-kubeconfig | grep token` vs Secret y rotar **los 4 nodos** (los tokens se desincronizan por pares; la 2ª y 3ª rotación fueron el 2026-08-29 y el 2026-10-01). Con `kubectl` siendo alias a `lxc exec k8s-master-1 -- kubectl`, todo se hace desde D1. Verificar con `sha256sum` de los 4 kubeconfig; no reinicia `calico-node` ni afecta a pods en marcha (ver `03-Aplicaciones.md`).
- **Jellyfin 12 API** (`verificado 2026-10-01`, `jellyfin 12.1.0`): la API key **exige** `Authorization: MediaBrowser Token="<key>", Client=…, Device=…, Version=…`; la cabecera `X-Emby-Token` devuelve `401` indistinguible de un token caducado. Además `POST /Library/VirtualFolders` toma **parámetros de query** (`name`/`collectionType`/`paths`), no cuerpo JSON (un body válido da `400 {"name":["The name field is required."]}`) y **no existe `library.xml`**: las librerías se declaran por API (`GET /Library/VirtualFolders` es la fuente de verdad). Verificar manifests con `kubectl apply --dry-run=server`, no solo con un parser YAML.
- **aMule deja las descargas en la RAÍZ de `IncomingDir`** (`verificado 2026-10-05`): su desplegable *«Carpeta de destino»* en la WebUI viene por defecto en `IncomingDir`, no en la subcarpeta `movies`. Por eso existe `CronJob amule-inbox-router` (`*/10`, `files/multimedia/amule-inbox-router.yaml`): mueve el vídeo suelto a `/data/media/movies` y lo renombra a `Título (Año).ext`; `amule-music-organizer` (`*/29`) hace lo propio con el audio a `/data/media/music`. **No hay que tocar la WebUI**. Señal de salud: `kubectl -n multimedia exec deploy/amule -- du -sh /data/amule/incoming` debe dar `5.0K`. Un escaneo correcto no es un pipeline correcto: `jellyfin-auto-scan` completaba con `HTTP 204` mientras 13,9 GiB eran invisibles, porque reindexar `/data/media/movies` no puede detectar que le falta un fichero que nunca llegó. Postmortem: `incidentes/20261005_amule-peliculas-inbox.md`.
- **NFS con ACL por defecto**: `stat` y `ls` sin `+` no las muestran. `/data/media/movies` es `775 nobody:nobody` y un UID 1000 caería en «others» (`r-x`), pero `setpriv --reuid=1000 … test -w /data/media/movies` → `W`. **Comprobar permisos con el UID real del proceso, nunca como root**: root escribe casi siempre y enmascara el problema hasta que el CronJob falla en vacío.
- **`spec.timezone` no existe en CronJobs aquí**: requiere el feature gate `CronJobTimeZone` (K8s ≥1.27) y este API server responde `strict decoding error: unknown field "spec.timezone"`. `yaml.safe_load` lo acepta; solo `kubectl apply --dry-run=server` lo detecta. Los otros CronJobs tampoco lo llevan, y da igual para `*/10` o `0 * * * *`.
- **WireGuard split-tunnel**: D1/D2 `AllowedIPs 10.8.0.0/24,fd42:42:42::/64` (no `0.0.0.0/0`), DV0 `PostUp ip route replace 192.168.1.0/24 dev wg0`; `wg syncconf` no toca rutas — `wg-quick down/up` sí. `PersistentKeepalive 25` para NAT.
- **Vault Obsidian**: `.obsidian/` gitignored; enlaces internos markdown válidos.
