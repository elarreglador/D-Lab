# Informe de Incidente: saturación de E/S en D2, LXD sin líder y monitorización sin datos

**Fecha:** 2026-12-19 (13:20-17:30 UTC)
**Equipos Afectados:** D2 (OptiPlex 3050; contenedores LXC `k8s-master-2` y `k8s-worker-2`), API de Kubernetes, pod de OpenCode, monitorización (`monitoring`: Prometheus/Grafana) y landing pública
**Estado:** RESUELTO
**Severidad:** Alta (API intermitente y monitorización caída; sin pérdida de datos de usuario)

## Descripción

Durante la instalación del cliente `bw` en el PVC de OpenCode se hicieron sobre
NFS operaciones masivas de metadatos (extracción de tar, `chown -R`, `rm -rf`) en
el brick Gluster de D2 (HDD, `fsync` ~66 ms). A partir de ahí:

- `lxc` dejó de responder: `Failed beginning transaction: failed to create dqlite connection: no available dqlite leader server found`.
- `kubectl` respondía de forma intermitente con `net/http: TLS handshake timeout` y, una vez, `Forbidden` a `kubernetes-admin`.
- La estadística de Grafana cayó y los paneles de DV0/D1/D2 de la landing mostraban «No data».

## Causa Raíz

### 1. Saturación de E/S por operaciones masivas sobre Gluster/NFS

Cada operación de metadatos sobre el HDD cuesta decenas de ms. Miles de
ficheros saturaron el disco: presión de E/S `some=97%`, `full=51%`,
`load average` 14-19. El daemon LXD de D2 (dqlite) dejó de conseguir transacciones.

### 2. El reinicio de `snap.lxd.daemon` reinició los contenedores

Para recuperar LXD reinicié el daemon. Los procesos de `kubelet`, `etcd` y
`kube-apiserver` de `k8s-master-2`/`k8s-worker-2` aparecieron con ~1,5 min de
vida y el `dmesg` mostraba recargas de perfiles AppArmor a las 13:21:33 y
13:21:42: los contenedores se reiniciaron. Con etcd de 2 miembros, perder uno
elimina el quórum y el API Server deja de escribir/responder con normalidad.

### 3. Endpoints de monitorización en una IP inalcanzable

Tras el reinicio, Prometheus se reprogramó a `k8s-worker-2` (D2). Los
`Endpoints` de `host-node` y `dv0-host` apuntaban a `192.168.1.12`, la IP del
host que aloja ese LXC. Por el aislamiento macvlan, un pod en D2 no puede
alcanzar la IP de su propio host: los tres targets quedaron `up=0` con
`no route to host`. Los exporters seguían vivos (respondían `200` desde G9 y
desde un pod de `k8s-worker-1`).

### 4. Grafana funcionaba al borde de sus límites

Grafana tenía un pico de 7 días de **496 MiB** frente a un límite de **512 Mi**,
y los sidecars (`~76 MiB`) no tenían límites. El nodo `k8s-worker-1` estaba con
los límites de memoria sobrecomprometidos al 125 %. Los `OOMKilled` eran
crónicos, no solo del incidente.

## Solución

- **Acceso a los exporters**: tres dispositivos `proxy` de LXD en
  `k8s-worker-2` con `bind=instance`, que escuchan en la IP del LXC y conectan
  al host:
  - `.32:19100` → `.12:19100` (relay D1)
  - `.32:19200` → `.12:19200` (relay DV0)
  - `.32:19300` → `.12:9100` (exporter del host D2)
  Los `Endpoints` de `files/monitoring/host-node.yaml` y `dv0-host.yaml`
  apuntan ahora a `192.168.1.32`.
- **Prometheus**: probes a `10 s`/`30 s`/`6`, `query.maxConcurrency=4`,
  `query.timeout=30s`, `scrapeInterval=60s`, `retention=48h`, y retirados los
  ServiceMonitors sin métricas (`kube-proxy`, `kube-scheduler`,
  `kube-controller-manager`, `kube-etcd`).
- **Grafana**: plugins preinstalados desactivados, 7 dashboards sin utilidad
  desprovisionados (23 restantes), límite `1Gi` y sidecars `64Mi/128Mi`.
- **OpenCode**: `ADB_SERVER_SOCKET` como variable del Deployment y `kubectl`
  enlazado en `.toolchain/bin` (OpenCode antepone su toolchain al PATH).

Detalle reproducible en `files/monitoring/optimizacion-monitoring.md`,
`prom-patch.yaml` y `grafana-patch.yaml`.

## Verificación

- **`(verificado 2026-12-19)`** `kubectl get nodes` → 4 nodos `Ready` tras recuperar el quórum.
- **`(verificado 2026-12-19)`** `up{job=~"host-node|dv0-host"}` → **1** para `host-node d1`, `host-node d2` y `dv0-host dv0`.
- **`(verificado 2026-12-19)`** `count by (host, job) (node_cpu_seconds_total{job=~"host-node|dv0-host"})` → 32/32/8 series (D1/D2/DV0).
- **`(verificado 2026-12-19)`** Las expresiones exactas de los paneles D1/D2 devuelven valor: CPU D2 `21,65 %`, RAM D1 `95,29 %`, RAM D2 `71,14 %`.
- **`(verificado 2026-12-19)`** Prometheus `2/2 Running`, 0 reinicios (antes `1/2 CrashLoopBackOff`, 58). Grafana `3/3 Running`; memoria medida tras el cambio: **194 MiB** (pico anterior 496 MiB).

## Lecciones Aprendidas

1. **No hacer operaciones masivas de metadatos sobre NFS/Gluster desde pods.**
   `chown -R`, `rm -rf` o extraer miles de ficheros saturan el HDD y afectan a
   todo el sistema (LXD, etcd, API). Hacerlo en ventana, del lado del servidor o
   con un único flujo secuencial.
2. **Reiniciar `snap.lxd.daemon` no es inocuo.** En este entorno reinicia los
   contenedores; con etcd de 2 miembros, eso tumba el quórum. Debe hacerse en
   ventana o sobre un contenedor concreto.
3. **Un endpoint debe ser alcanzable desde cualquier nodo.** Usar la IP del
   LXC (con proxy) en vez de la IP del host evita fallos que dependen de dónde
   se programe el pod.
4. **Los límites se fijan con medición, no con estimación.** Grafana llevaba
   meses al borde del OOM; ahora tiene margen y los sidecars tienen límites.
5. **Prometheus con `emptyDir` pierde el histórico en cada reinicio.** Si se
   quiere retención real de 24-48 h, hace falta un PV local en NVMe.
6. **Nunca operar directamente sobre un brick de Gluster.** Ese día se hizo un
   `mv` sobre un brick para reconstruir el prefijo de herramientas; se revirtió
   de inmediato y la operación se repitió a través del cliente NFS. El estado
   final quedó verificado, pero el procedimiento correcto es siempre el cliente.

## Limitaciones y pendientes

- El TSDB de Prometheus sigue en `emptyDir`: retención 48 h dentro de un pod, pero se pierde al reiniciarlo.
- D1 tiene la RAM al ~95 % (≈360 MiB disponibles); es el origen de los OOM de los sidecars de Grafana.
- El panel público de Grafana se pierde al recrear el pod: repetir `grafana-user.sh` → `ensure-public-dashboard.sh` → `deploy-landing.sh`.
- Un tercer miembro de etcd (D3) eliminaría la pérdida de quórum con un master caído.

## Referencias

- `files/monitoring/optimizacion-monitoring.md`, `prom-patch.yaml`, `grafana-patch.yaml`, `host-node.yaml`, `dv0-host.yaml`
- `specs/05-telefono-android.md`, `specs/06-vaultwarden.md`
- `03-Aplicaciones.md` § Monitorización, `04-Operaciones.md`
