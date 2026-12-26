# Informe de Incidente: AdGuard Home en CrashLoopBackOff por lock NFSv4 sobre `sessions.db` (DNS LAN caído)

**Fecha:** 2026-12-26
**Equipos Afectados:** `k8s-worker-1` (192.168.1.31, poseedor del VIP NFS `192.168.1.30`), `k8s-worker-2` (192.168.1.32, brick Gluster + pod original), namespace `adguard`, PVC `adguard-data` (`nfs-storage-v4`), DNS LAN `192.168.1.61`
**Estado:** RESUELTO
**Severidad:** Alta (AdGuard DNS inoperativo → toda la LAN sin resolución filtrada)

---

## Descripción

AdGuard Home llevaba **52 reinicios** en `CrashLoopBackOff` y el DNS de la LAN (`192.168.1.61`, LoadBalancer `adguard-dns`) no respondía: `dig +short @192.168.1.61 elarreglador.eu` → timeout. El equipo del Señor estaba temporalmente en DNS `8.8.8.8` (cambio manual suyo) mientras se diagnosticaba.

El contenedor moría en ~1,2 s de vida antes de levantar DNS o WebUI, repitiendo siempre el mismo log:

```
[error] session_storage: opening db filename=/opt/adguardhome/work/data/sessions.db err=timeout
[fatal] initializing auth module: creating session storage: timeout
```

`sessions.db` es una base **bbolt** que AdGuard abre con un timeout de lock muy corto (~1 s). Sobre NFSv4 ese `flock` se traduce a un lock POSIX gestionado por `nfs-ganesha` sobre GlusterFS replica 2.

**Impacto:** clientes LAN con DNS → `192.168.1.61` perdían resolución filtrada. No fue `OOMKilled`, ni fallo de liveness, ni corrupción del fichero, ni falta de espacio en el PVC `adguard-data` (2 Gi con ~15 MiB usados).

---

## Causa Raíz

**Un lock POSIX sobre `sessions.db` quedó retenido en el servidor NFS, y ningún arranque posterior del pod lograba adquirirlo.**

El lock residía en el estado NFSv4 de `nfs-ganesha` **del nodo que posee el VIP `192.168.1.30`**, que es `k8s-worker-1` (`ip -br addr` → `eth0 … 192.168.1.31/24 192.168.1.30/24`). Todos los montajes de PVCs NFS del clúster pasan por ese VIP, así que el servidor NFS real de ese montaje es el Ganesha de D1, **no** el del nodo donde corría el pod (`k8s-worker-2`).

Qué despidió el lock originalmente es circunstancial, no definitivo: en `ganesha.log`/`ganesha-gfapi.log` hay pausas RPC (`svc_vc_wait recv errno 110/104 (will set dead)`), errores `EBADFD`/`remote operation failed` en operaciones `client_pre_lk_v2` en días previos y `nfs_health :DBUS :WARN Health status is unhealthy` intermitente. Una pausa breve de Gluster/Ganesha en el momento en que AdGuard intentaba abrir `sessions.db` basta para agotar el timeout de ~1 s; al fallar, el pod muere **antes** de normalizar el lock, el lock queda colgado en el servidor y el bucle se autoreduce: 52 reinicios idénticos.

---

## Evidencia (verificado 2026-12-26)

```
# Log del pod (repetido en cada intento de arranque):
kubectl -n adguard logs deploy/adguard --previous
→ [error] session_storage: opening db filename=/opt/adguardhome/work/data/sessions.db err=timeout
→ [fatal] initializing auth module: creating session storage: timeout

# Gluster sano:
gluster volume status vol-storage   → ambos bricks Online
showmount -e localhost              → /vol-storage (everyone)

# Lock local en el brick (k8s-worker-2): el fichero y Gluster están sanos
lxc exec k8s-worker-2 -- sh -c 'exec 9<>/mnt/data/brick/adguard-adguard-data-pvc-023bd992-5582-468e-85f3-2d5cb074d479/data/sessions.db; flock -n 9 && echo LOCAL_FLOCK_OK || echo LOCAL_FLOCK_BUSY'
→ LOCAL_FLOCK_OK

# Lock desde un pod con el PVC por NFS: el lock está en la capa NFSv4, no en el disco
kubectl -n adguard run flock-probe … (pod con volumeMount /opt/adguardhome/work ← PVC adguard-data, exec 9<>sessions.db; flock -n 9 …)
→ NFS_FLOCK_BUSY

# fuser en el brick: glusterfsd tenía el fd abierto, pero el flock local era OK
lxc exec k8s-worker-2 -- fuser -v …/sessions.db
→ root 589 F.... glusterfsd        ← fd abierto ≠ lock retenido localmente

# Reinicio en el nodo equivocado: sin efecto
lxc exec k8s-worker-2 -- systemctl restart nfs-ganesha   → active, export visible, pod sigue CrashLoopBackOff
#   (el pod montaba por el VIP 192.168.1.30, no por el Ganesha local)

# El VIP está en k8s-worker-1:
lxc exec k8s-worker-1 -- ip -br addr | grep 192.168.1.30
→ eth0@if2 UP 192.168.1.31/24 192.168.1.30/24 fe80::216:3eff:fe6e:bd90/64
```

---

## Solución Aplicada

1. **Reiniciar `nfs-ganesha` en el nodo que posee el VIP** (sin tocar PVC ni datos de configuración):

   ```bash
   lxc exec k8s-worker-1 -- systemctl restart nfs-ganesha
   lxc exec k8s-worker-1 -- systemctl is-active nfs-ganesha   → active
   lxc exec k8s-worker-1 -- showmount -e localhost | grep /vol-storage → /vol-storage (everyone)
   ```

2. **Dejar que el Deployment reintente** (el CrashLoopBackOff ya lo hace solo). El siguiente intento de arranque (12:30:53Z) salió del loop:

   ```
   12:30:54.232502 [info] webapi: initializing
   12:30:55.240644 [info] dnsproxy: upstream mode is set mode=load_balance
   ...
   ```

   AdGuard recreó `sessions.db` (16 KiB, `Dec 26 12:30`). `AdGuardHome.yaml` (14,5 KiB), `filters/`, `querylog.json` y `stats.db` intactos.

   Nota de transparencia: durante el diagnóstico, una sonda abrió `sessions.db` con `exec 9>/opt/…/sessions.db` en lugar de `9<>`, lo que **truncó** el fichero anterior (32 KiB, del 16/12). Solo contenía sesiones de la WebUI; las sesiones abiertas quedaron invalidadas y hay que iniciar sesión de nuevo. El gotcha quedó documentado en `AGENTS.md` («al sondar locks, abrir con `exec 9<>fichero`, nunca `9>`»).

3. Colateral observado al arrancar (no bloqueante, AdGuard funcionó igual): `permcheck: warning: found unexpected permissions type=directory path=/opt/adguardhome/work perm=0777 want=0700` — el directorio `work` del PVC tiene `0777` por el squashing NFS; se deja como estaba.

---

## Verificación

* **`(verificado 2026-12-26)`** `kubectl -n adguard get pods -l app=adguard` → `adguard-b5cb6f7bb-x7pwb 1/1 Running` (6 reinicios históricos acumulados del loop, ya estable); `kubectl -n adguard exec deploy/adguard -- ls -l …/data/sessions.db` → `16384 Dec 26 12:30`.
* **`(verificado 2026-12-26)`** `dig +short @192.168.1.61 elarreglador.eu` → `82.223.50.169`.
* **`(verificado 2026-12-26)`** `dig +short @192.168.1.61 google.com` → `216.58.205.46` (resolución recursiva recuperada).
* **`(verificado 2026-12-26)`** `curl -s -o /dev/null -w '%{http_code}' https://adguard.elarreglador.eu` → `302` (login WebUI).
* **`(verificado 2026-12-26)`** `curl -s -o /dev/null -w '%{http_code}' https://elarreglador.eu` → `200`.
* El DNS de este equipo sigue apuntando a `8.8.8.8` (cambio manual del Señor mientras AdGuard estuvo caído); `192.168.1.61` ya responde correctamente si se quiere volver.

---

## Lecciones Aprendidas

1. **El servidor NFS real de un montaje es el nodo que posee el VIP, no donde corre el pod.** Reiniciar `nfs-ganesha` en el nodo del pod no libera un lock si el montaje pasa por el VIP en otro nodo. Comprobar antes: `ip -br addr | grep 192.168.1.30`.
2. **Un timeout de lock corto (bbolt ~1 s) convierte una incidencia transitoria de NFS/Gluster en un `CrashLoopBackOff` permanente.** El pod muere antes de normalizar el lock; el lock colgado bloquea todos los reintentos hasta que se reinicia el servidor NFS.
3. **Un DNS caído es silencioso para los clientes con caché:** el fallo aparece cuando expira el TTL, no al caerse el servicio. El equipo ya estaba en `8.8.8.8` por eso.
4. **Al sondar locks sobre NFS, abrir con `exec 9<>fichero` (lectura+escritura sin truncar).** `9>` trunca el fichero: destruyó `sessions.db` durante el diagnóstico (solo sesiones WebUI; sin impacto en filtros/config/querylog/stats).
5. **`fuser -v` mostrando `glusterfsd F` sobre el brick no implica lock retenido localmente:** el flock local era `OK` y el lock estaba en la capa NFSv4 del servidor. No confundir fd abierto con lock POSIX retenido.

---

## Prevención / Recomendaciones

1. **Gotcha ya documentado en `AGENTS.md`** (`verificado 2026-12-26`): reiniciar `nfs-ganesha` en el nodo del VIP; sondar locks con `exec 9<>`.
2. **Detectar DNS caído antes que el equipo** (pendiente en `TODO.md`): alerta cuando `dig @192.168.1.61` falle N veces seguidas. Este incidente se detectó porque el Señor lo notó, no por monitorización.
3. **Migrar `adguard-data` de `nfs-storage-v4` a `local-static`** (paracaídas como `jellyfin-config-local`): sacaría bbolt de Gluster-HDD/NFS y eliminaría esta clase de lock NFSv4. Queda propuesto, **sin aplicar** — requiere decisión del Señor (pérdida de replicación Gluster a cambio de lock local).
4. En el arranque controlado `D-lab_start.sh` ya existe el reinicio de `nfs-ganesha` en el nodo del VIP (`systemctl restart nfs-ganesha` cuando `showmount -e` falla); este incidente confirma que conviene ejecutarlo también en paradas/arranques parciales de pods con bbolt sobre NFS.

---

## Referencias

* `AGENTS.md` — gotcha «Lock NFSv4 sobre bases de datos (bbolt/SQLite)» (`verificado 2026-12-26`)
* `incidentes/20261014_nfs-ganesha-glusterfs-race.md` — mismo stack (NFS-Ganesha/GlusterFS + PVC `adguard-data`)
* `incidentes/20260906_jellyfin-lentitud.md` — NFS/GlusterFS sobre bases de datos SQLite
* `files/adguard/adguard.yaml` — Deployment con PVC `adguard-data` montado en `/opt/adguardhome/work`
* `files/adguard/pvc.yaml` — PVC `adguard-data` 2Gi RWO `nfs-storage-v4` (NFSv4 `minorversion=0` sobre `192.168.1.30`)
* `04-Operaciones.md` — procedimiento arranque/parada + matriz de riesgos
* `TODO.md` — entrada en `## Fix` con el resumen de la reparación
