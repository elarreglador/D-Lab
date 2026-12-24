# Informe de Incidente: películas de aMule invisibles en Jellyfin por CronJobs suspendidos

**Fecha:** 2026-12-24
**Equipos Afectados:** `k8s-worker-2` (192.168.1.32, aMule), `k8s-worker-1` (192.168.1.31, Jellyfin), namespace `multimedia`
**Estado:** RESUELTO (pipeline reactivado, catálogo corregido y verificado)
**Severidad:** Media (funcionalidad ausente; ningún dato perdido — las descargas seguían en `/data/amule/incoming`)

## Descripción

Películas terminadas en aMule entre el 20 y el 22-dic (siete de *Harry Potter* y seis de
*Ice Age*) y música del 23-dic (Elton John, ZZ Top) no aparecían en el listado de
películas de Jellyfin en la TV. El síntoma era idéntico al del incidente
`20261005_amule-peliculas-inbox.md`: ficheros terminados en la **raíz** de
`/data/amule/incoming` y catálogo de Jellyfin sin esas entradas.

La diferencia está en la causa: el enrutado `amule-inbox-router` sí existía y estaba
sano, pero **no se estaba ejecutando**.

## Causa Raíz

Los cinco CronJobs del namespace `multimedia` llevaban suspendidos desde el
**2026-12-20T13:42:52–53Z** (`managedFields` → `manager: kubectl-patch`, campo
`f:spec.f:suspend`), con `lastScheduleTime` 2026-12-20T13:00–13:42Z. La pausa coincide
con la ventana posterior a la saturación de E/S del 19-dic
(`incidentes/20261219_d2-io-lxd-monitorizacion.md`), pero **no quedó documentada** ni
en el repo ni en `TODO.md`, así que el estado real divergió de lo declarado.

Consecuencias encadenadas:

1. `amule-inbox-router` (`*/10`) no movió el vídeo a `/data/media/movies`: 13 ficheros
   (~28 GiB) se acumularon en el inbox.
2. `amule-music-organizer` (`*/29`) no clasificó el audio nuevo a `/data/media/music`.
3. `jellyfin-auto-scan` (`0 * * * *`) no lanzó `/Library/Refresh`, así que aunque los
   ficheros hubieran llegado a la biblioteca, Jellyfin no los habría indexado de inmediato.
4. `music-cover-art` y `jellyfin-db-backup` también quedaron detenidos.

**Por qué no lo detectó nada:** un CronJob suspendido no crea Jobs, no escribe logs y no
dispara `KubeJobFailed`. Es ausencia pura, no un fallo visible. Y como en el incidente
del 2026-10-05, un escaneo correcto no habría podido detectar ficheros que nunca llegaron
a `/data/media/movies`.

**Gotcha de la recuperación:** la pausa se aplicó con `kubectl patch`, que **no** actualiza
`kubectl.kubernetes.io/last-applied-configuration` (el manifiesto en el cluster no incluye
`spec.suspend`). Por tanto `kubectl apply -f` y `./scripts/deploy-multimedia.sh` dejan
`suspend: true` intacto: hace falta un `patch` explícito a `false`.

### Descartado durante el diagnóstico

- Token `jellyfin-apikey` y autenticación Jellyfin 12: `GET /Items` con la cabecera
  `Authorization: MediaBrowser Token=…` → `200`.
- Librerías (`Películas`, `Series`, `Música`, `Collections`), pods y permisos: correctos.
- Almacenamiento: Gluster `vol-storage` con ambos bricks `Online`, export NFS activo,
  158 GiB libres y presión de E/S baja (`some avg10` 3,37 % en D1 / 1,69 % en D2).

## Solución

Reactivación explícita de los cinco CronJobs, sin pasadas manuales (por decisión del
Señor, dejando actuar a los disparos programados):

```bash
for cj in amule-inbox-router amule-music-organizer jellyfin-auto-scan \
          jellyfin-db-backup music-cover-art; do
  kubectl -n multimedia patch cronjob "$cj" -p '{"spec":{"suspend":false}}'
done
```

Próximas ejecuciones naturales tras la reactivación (el cluster programa en UTC; hora
local Europe/Madrid = UTC+1 en diciembre):

| CronJob | Schedule (UTC) | Próxima (UTC) | Próxima (CET) |
|---|---|---|---|
| `amule-music-organizer` | `*/29 * * * *` | 2026-12-24 16:29 | 17:29 |
| `amule-inbox-router` | `*/10 * * * *` | 2026-12-24 16:30 | 17:30 |
| `music-cover-art` | `10,39 * * * *` | 2026-12-24 16:39 | 17:39 |
| `jellyfin-auto-scan` | `0 * * * *` | 2026-12-24 17:00 | 18:00 |
| `jellyfin-db-backup` | `0 3 * * 1,4` | 2026-12-28 03:00 | 04:00 |

## Verificación

* **`(verificado 2026-12-24)`** `kubectl -n multimedia get cronjob` → los cinco con
  `SUSPEND false`; `amule-inbox-router` con `LAST 2026-12-24T16:20:00Z` (primer disparo
  natural tras el patch).
* **`(verificado 2026-12-24)`** `kubectl -n multimedia logs job/amule-inbox-router-29968820`
  → `Complete 1/1 6s`, `Resumen: 13 movidos, 0 saltados, 0 errores`: siete releases de
  *Harry Potter* y seis de *Ice Age* renombrados a `Título (Año).ext` en
  `/data/media/movies` mediante `os.replace` (instantáneo sobre el mismo NFS).
* **`(verificado 2026-12-24)`** `kubectl -n multimedia exec deploy/amule -- du -sh /data/amule/incoming`
  → `2.0G` (antes `35G`); el resto son `.mp3`/`.rar`/`.kar`/`.midi`, que no forman
  parte del enrutado de vídeo y serán clasificados por `amule-music-organizer` en su
  disparo de las 16:29 UTC.
* **`(verificado 2026-12-24)`** Antes de la reactivación,
  `GET /Items?Recursive=true&IncludeItemTypes=Movie&SearchTerm=Harry` →
  `TotalRecordCount: 0`, confirmando que el síntoma era ausencia de enrutado y no de
  metadatos. Tras el escaneo, `GET /Items?…&SearchTerm=Harry` → **7** y
  `GET /Items?…&SearchTerm=Ice Age` → **5**, todos con año y póster de TMDB;
  `4 Harry Potter Y El Caliz De Fuego (2005).avi` emparejó correctamente.

### Ajustes de catálogo y hallazgo colateral (`verificado 2026-12-24`)

Al revisar las fichas aparecieron dos defectos de catálogo, corregidos por decisión
expresa del Señor:

1. **`Harry Potter Y Las Reliquias De La Muerte Parte I.avi` estaba identificado como
   *Parte 2* (2011, `Tmdb 12445`).** Se renombró a
   `Harry Potter Y Las Reliquias De La Muerte Parte I (2010).avi` y un
   `POST /Library/Refresh` reindexó el fichero: ahora es *«Harry Potter y las
   Reliquias de la Muerte - Parte 1»* (2010, `Tmdb 12444`, `Imdb tt0926084`) con
   póster. La identificación correcta se verificó antes contra
   `POST /Items/RemoteSearch/Movie`.
2. **Dos copias de *«Ice Age: La edad de hielo»* (2002, `Tmdb 425`)**:
   `Ice Age 1 (2002).mkv` (1,6G, 1080p HEVC) y `La Edad De Hielo (2002).mkv`
   (14G, 4K HDR x265). Por decisión del Señor se **borró la de 14G** y se conservó
   la de 1,6G; `GET /Items?…&SearchTerm=Ice Age` → 5 entradas sin duplicados y
   `df -h /data` pasó de 281G a 269G usados. También se retiraron las 8 imágenes
   complementarias huérfanas que Jellyfin había dejado junto a los dos ficheros
   antiguos.

**Hallazgo colateral — cuarta rotación del token CNI de Calico:** durante la
verificación, `jellyfin-auto-scan-29968860` quedó en `ContainerCreating` en
`k8s-worker-2` con `FailedCreatePodSandBox … calico … error getting ClusterInformation:
connection is unauthorized: Unauthorized`. Los cuatro kubeconfig tenían **tres hashes
distintos** y ninguno coincidía con el Secret `calico-cni-plugin-token`. Se aplicó el
procedimiento documentado: copia `calico-kubeconfig.bak-20261224` en los cuatro nodos
(D1: `k8s-master-1`, `k8s-worker-1`; D2: `k8s-master-2`, `k8s-worker-2`), sustitución
del campo `token:` por el del Secret y verificación byte a byte contra el Secret
(`sha256 d5d30b3c…` en el token de los 4 nodos; sin imprimir el token). Tras la rotación
el Job `jellyfin-auto-scan-29968860` completó `1/1` con `HTTP 204`. No requirió
reiniciar `calico-node` ni afectó a los pods en marcha.

## Lecciones Aprendidas

1. **Reanudar también es una operación que hay que documentar.** Pausar CronJobs por
   mantenimiento de E/S es legítimo, pero sin registro escrito el clúster declara un
   pipeline sano que lleva días muerto. Toda pausa temporal debe quedar en `TODO.md` o
   en un incidente, con la condición para reanudarlo.
2. **`suspend` aplicado por `patch` sobrevive a `kubectl apply`.** Al no entrar en
   `last-applied-configuration`, un despliegue posterior del manifiesto no lo limpia.
   Para reactivar hace falta `patch ... '{"spec":{"suspend":false}}'`; conviene
   declarar `suspend: false` en los manifiestos o usar `--server-side`.
3. **Un suspendido es invisible para la monitorización basada en fallos.** No genera
   Jobs ni `KubeJobFailed`: hay que vigilar el campo `spec.suspend` y la señal de dato
   (`du -sh /data/amule/incoming`, `GET /Items`), no solo el estado de los Jobs.
4. **El mismo síntoma puede tener causas distintas.** El postmortem del 2026-10-05
   apuntaba a un router inexistente; aquí el router existed y el fallo estaba en el
   control de programación. Hay que verificar `get cronjob` antes de concluir.

## Limitaciones conocidas

- Los `.rar` de música y los `.kar`/`.midi` del inbox siguen sin procesar: ningún
  CronJob descomprime archivos. Se dejan intactos por decisión del Señor.
- `.mp4` pertenece a `VIDEO_EXT` del router y a `AUDIO_EXT` del organizador de música;
  si llega un `.mp4` aMule, el primero de los dos en ejecutarse lo toma. No se modifica
  hoy; queda como mejora pendiente.
- El renombrado automático no consulta TMDB, así que nombres con prefijos numéricos o
  sin año pueden requerir ajuste manual tras el escaneo.

## Recomendaciones

1. Añadir una alerta sobre `du -s /data/amule/incoming` (ya pendiente en `TODO.md`):
   es la única señal que detecta tanto un router caído como un router suspendido.
2. Añadir una comprobación de `spec.suspend` al script de verificación repo↔clúster
   (también pendiente en `TODO.md`), para que un `patch` manual no pase desapercibido.
3. Declarar `suspend: false` en los manifiestos de los CronJobs activos o emplear
   `kubectl apply --server-side` en `deploy-multimedia.sh`, de modo que un despliegue
   reanude lo suspendido.

## Referencias

* `incidentes/20261005_amule-peliculas-inbox.md` (mismo síntoma, causa distinta)
* `incidentes/20261001_jellyfin-musica-aMule.md`
* `incidentes/20261219_d2-io-lxd-monitorizacion.md` (ventana de la pausa)
* `files/multimedia/amule-inbox-router.yaml`, `amule-music-organizer.yaml`,
  `jellyfin-auto-scan.yaml`, `scripts/deploy-multimedia.sh`
* `03-Aplicaciones.md` § Flujo automático descarga → catálogo
