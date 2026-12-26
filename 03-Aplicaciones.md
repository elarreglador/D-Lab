# 03-Aplicaciones — Aplicaciones del cluster: pods y configuración

**Objetivo**: documentar las aplicaciones desplegadas en el cluster Kubernetes de D-Lab: sus pods (workloads, imágenes, réplicas, recursos), su configuración específica y cómo se aplican los cambios. **Este documento es público (GitHub): no incluye credenciales ni secretos.** Las credenciales viven en `info_sensible/` (gitignored) o se pasan por variable de entorno a los scripts, nunca en este repo.

**Contexto**: ver [README-TECH.md](./README-TECH.md#fase-12--monitoreo-y-observabilidad) para el procedimiento de instalación. Manifiestos del repo en `files/`.

---

## Stack multimedia simplificado (Jellyfin + qBittorrent + aMule)

Descarga manual por dos vías — **qBittorrent (torrent)** y **aMule (eDonkey/KAD)** — → servidor de medios **Jellyfin**. Namespace `multimedia`. **Simplificado el 2026-08-29**: retirados Jellyseerr, Sonarr, Radarr, Prowlarr, FlareSolverr y es-badge; se mantiene Jellyfin y qBittorrent, se añade aMule. **No existe cadena automática *arr**: no hay indexadores, ni Prowlarr/FlareSolverr, ni Sonarr/Radarr, ni Jellyseerr. Motivo: complejidad excesiva de la automatización para el uso real. Manifiestos retirados conservados en `files/multimedia/_retirado/` y `scripts/_retirado/` (ver git log).

### Resumen de workloads

| App | Workload | Imagen | Servicio | Puerto | IP LAN | Nodo (selector) |
|-----|----------|--------|----------|--------|--------|---------------------|
| Jellyfin | Deployment (1) | lscr.io/linuxserver/jellyfin | `jellyfin` | 8096 | `192.168.1.53` | worker (`eu.elarreglador/worker=true`) |
| qBittorrent | Deployment (1) | lscr.io/linuxserver/qbittorrent | `qbittorrent` | 8080 | `192.168.1.58` | worker (`eu.elarreglador/worker=true`) |
| qBittorrent (torrent) | idem | — | `qbittorrent-torrent` | 6881 T/U | `192.168.1.59` | idem |
| aMule | Deployment (1) | ngosang/amule | `amule` | 4711 | `192.168.1.54` | worker (`eu.elarreglador/worker=true`) |
| aMule (P2P) | idem | — | `amule-p2p` | 4662/T 4672/U 4665/U | `192.168.1.55` | idem |

### Almacenamiento

- **`media-data`**: PVC 400Gi RWX sobre `nfs-storage-v4` (GlusterFS/NFS-Ganesha, VIP `192.168.1.30`), montado en `/data` en los 3 Deployments (`files/multimedia/{qbittorrent,jellyfin,amule}.yaml:77,66,89` → `/data`). Subárboles: `/data/media/{tv,movies,music}` (biblioteca Jellyfin), `/data/torrents/{tv,movies,music}` (qBittorrent) y `/data/amule/{incoming,temp}` (aMule). Owner `1000:1000` (`abc`).
- **Configs**: `qbittorrent-config` 2Gi RWO `nfs-storage-v4` → `/config`, `amule-config` 2Gi RWO `nfs-storage-v4` → `/home/amule/.aMule` (móviles `eu.elarreglador/worker=true`), **jellyfin-config-local** 2Gi RWO `local-static` → `/config` (`files/multimedia/storage-local-jellyfin.yaml:11` `hostPath /srv/k8s-local/jellyfin`, `PV` por worker `k8s-worker-1/2` `Retain`, `PVC Bound` a `worker-1`). `jellyfin-config` NFS (`files/multimedia/storage.yaml:40` `nfs-storage-v4`) permanece `Bound` 22d como respaldo hasta validar el paracaídas — **no es el PVC activo de Jellyfin** (el Deployment `files/multimedia/jellyfin.yaml:36` usa `jellyfin-config-local`). `qbittorrent/amule` siguen móviles; Jellyfin es móvil con paracaídas (ver abajo). Los `local-static` de Sonarr/Radarr/Prowlarr/Jellyseerr se eliminaron el 2026-08-29 (ver git log). Gotcha SQLite `fsync ~66 ms` documentado en `incidentes/20260906_jellyfin-lentitud.md` y `files/multimedia/_retirado/`.
- **Permisos de `/data`** (`verificado 2026-08-15`): los archivos vía NFS quedan con uid `4294967294` (squash) pero `chown 1000:1000` persiste (`abc:users`). El job `init-media-dirs` (`files/multimedia/init-media-dirs.yaml`) crea la estructura y los symlinks idempotentes (ver Flujo); reaplicar si se pierden permisos.

### Flujo automático descarga → catálogo (`verificado 2026-08-31`)

Sin `mv` manual ni `Scan` manual. Todo lo descargado por **qBittorrent** o **aMule** aparece en `/data/media` y Jellyfin lo indexa solo vía `CronJob` horario.

```
qBittorrent WebUI  https://torrent.elarreglador.eu (192.168.1.58:8080)
  |  .torrent/magnet → save_path=/data/torrents/movies (o /tv si se categoriza)
  v
PVC media-data 400Gi RWX nfs-storage-v4 (VIP 192.168.1.30) montado en /data
  |  /data/torrents/movies --symlink--> /data/media/movies   (a)
  |  /data/torrents/tv     --symlink--> /data/media/tv       (a)
  v
Jellyfin  https://jellyfin.elarreglador.eu (192.168.1.53:8096)
  |  librerías Movies → /data/media/movies, TV Shows → /data/media/tv
  |  CronJob jellyfin-auto-scan 0 * * * * (Forbid) → POST /Library/Refresh (b)
  v
Catálogo Jellyfin  BaseItems → /Items?SearchTerm=... (c)

aMule WebUI  https://amule.elarreglador.eu (192.168.1.54:4711)
  |  IncomingDir=/data/amule/incoming, TempDir=/data/amule/temp
  |  /data/amule/incoming/movies --symlink--> /data/media/movies   (a)
  |  /data/amule/incoming/tv     --symlink--> /data/media/tv       (a)
  +--> /data/amule/incoming (mismo PVC que qBittorrent)
  |      CronJob amule-inbox-router */10 * * * * (e) enruta el vídeo a /data/media/movies
  |      CronJob amule-music-organizer */29 * * * * (d) enruta el audio a /data/media/music
  |      CronJob archive-ingest */10 * * * * (g) descomprime RAR/ZIP/7z y enruta a Películas/Series/Música
  +--> CronJob jellyfin-auto-scan 0 * * * * (b) → POST /Library/Refresh (mismo que qBittorrent)

aMule (películas)  ficheros .mkv/.avi/… terminados en /data/amule/incoming
  |  CronJob amule-inbox-router */10 * * * * (e): Python solo-stdlib embebido;
  |  renombra a "Título (Año).ext" y mueve a /data/media/movies con os.replace
  v
/data/media/movies/  →  Jellyfin librería "Películas" (movies)

aMule (música)  ficheros .mp3/.flac/.ogg/.m4a terminados en /data/amule/incoming
  |  CronJob amule-music-organizer */29 * * * * (d): Python solo-stdlib embebido,
  |  lee ID3v2 → ID3v1 → nombre "Artista - Título"; sin apk/pip en runtime
  v
/ data/media/music/<Artista>/<Álbum>/   →  Jellyfin librería "Música" (music)
  |  CronJob music-cover-art 10,39 * * * * (f): MB/CAA + respaldo iTunes → cover.jpg
  |  + APIC en los .mp3; cache /data/media/.cover-art-cache.json (7 días para "none")

(a) Job init-media-dirs (files/multimedia/init-media-dirs.yaml:29) crea/mantiene los symlinks
    idempotentes; si existe un directorio real lo migra con mv -n a /data/media y lo
    reemplaza por ln -sf. Sin este paso el flujo se rompe tras un redeploy limpio.
    Crea además /data/media/music y el symlink /data/torrents/music. NO crea symlink
    de incoming/music: el organizer necesita un directorio real en incoming para
    poder mover los ficheros fuera.
(b) CronJob jellyfin-auto-scan (files/multimedia/jellyfin-auto-scan.yaml) cada 60 min,
    concurrencyPolicy Forbid, startingDeadline 300, activeDeadline 600, ttl 3600,
    imagen curlimages/curl:8.6.0, POST http://jellyfin:8096/Library/Refresh con API key
    (Secret jellyfin-apikey, gitignored). **Cabecera obligatoria desde Jellyfin 12:
    Authorization: MediaBrowser Token="<key>", Client=…, Device=…, Version=… — la
    cabecera X-Emby-Token devuelve 401 (ver notas operativas).** NetworkPolicy
    media-public (files/multimedia/networkpolicy-multimedia.yaml:55) permite
    podSelector: {} → 8096 intra-namespace para que el scanner alcance a Jellyfin.
    Sin el Cron, inotify sobre nfs-ganesha no propaga eventos entre pods y Jellyfin no
    ve el fichero hasta su ScheduledTask interna (horas). El script
    scripts/deploy-multimedia.sh garantiza de forma idempotente el Secret y la fila
    ApiKeys jellyfin-auto-scan (Job jellyfin-ensure-apikey con sqlite sobre
    jellyfin-config-local, INSERT OR IGNORE, espera a que jellyfin.db exista);
    si el Secret ya existe lo reutiliza, sin exponer el token en logs ni en git.
(c) BaseItems en jellyfin.db y API /Items; ver Verificación.
(d) CronJob amule-music-organizer (files/multimedia/amule-music-organizer.yaml):
    */29 * * * *, Forbid, activeDeadline 600, backoffLimit 0, imagen python:3.11-alpine,
    runAsUser 1000, readOnlyRootFilesystem true. Clasifica el audio suelto de
    incoming a /data/media/music/<Artista>/<Álbum> con os.replace (atómico) y es
    idempotente. Ignora los symlinks movies/tv de incoming (os.walk followlinks=False).
    Para lanzar una pasada sin esperar al schedule:
      kubectl -n multimedia create job --from=cronjob/amule-music-organizer organizer-manual
(e) CronJob amule-inbox-router (files/multimedia/amule-inbox-router.yaml), `verificado
    2026-10-05`: */10 * * * *, Forbid, startingDeadline 300, activeDeadline 600,
    backoffLimit 0, ttl 3600, imagen python:3.11-alpine, runAsUser/Group 1000,
    fsGroup 1000, readOnlyRootFilesystem true, sin red y sin dependencias.
    **Existe porque la WebUI de aMule deja las descargas terminadas en la RAÍZ de
    IncomingDir** (su desplegable "Carpeta de destino" viene por defecto en ese valor) y
    nada las movía: el escaneo automático funcionaba y aun así las películas eran invisibles.
    Mueve a /data/media/movies todo vídeo suelto en la raíz y lo renombra a
    "Título (Año).ext" (año entre paréntesis con prioridad; recorta en el primer paréntesis
    y token a token contra ~150 términos técnicos; conserva los números de 1-2 dígitos del
    título, porque hay sagas que acaban en número). Idempotente: si el destino existe con el
    mismo tamaño lo salta, y con
    tamaño distinto suffija "-2" sin sobrescribir. Ficheros de 0 bytes, ocultos, ".part",
    subtítulos, imágenes y audio quedan fuera (el audio lo lleva (d)); un nombre no
    interpretable se mueve tal cual, nunca se pierde. os.replace = rename dentro del
    mismo NFS, instantáneo. Latencia total descarga→pantalla: 1-70 min.
    Pasada inmediata: kubectl -n multimedia create job --from=cronjob/amule-inbox-router router-manual
    Postmortem: incidentes/20261005_amule-peliculas-inbox.md
(f) CronJob music-cover-art (files/multimedia/music-cover-art.yaml), `verificado
    2026-11-30`: 10,39 * * * * (10 min después de (d)), Forbid, startingDeadline
    300, activeDeadline 3600, ttl 3600, imagen python:3.11-alpine con initContainer
    que instala `mutagen` en un emptyDir `/opt/pylibs` (root FS de solo lectura),
    runAsUser/Group 1000, fsGroup 1000, 100m/128Mi → 1 CPU/512Mi. El script
    `files/multimedia/cover-art.py` se entrega como ConfigMap `music-cover-art-script`
    (binaryData; generado por deploy-multimedia.sh). Busca carátulas **reales** en
    MusicBrainz + Cover Art Archive (1 req/s, User-Agent con contacto) con respaldo
    de iTunes Search API; exige título normalizado ≥0,90 y artista en créditos, y
    prueba tanto los tags como los nombres de carpeta. Escribe `cover.jpg`/`cover.png`
    junto al álbum (Jellyfin da prioridad a imagen externa) e incrusta APIC tipo 3
    en los MP3 sin tocar otros tags. Salta álbumes que ya tienen imagen en Jellyfin
    o fichero local. Cache `.cover-art-cache.json`: `ok` permanente, `none` 7 días;
    los fallos de red **no** se cachean. `flock` evita solapamientos (los Jobs
    manuales no respetan Forbid). Además propaga la imagen del álbum a TODOS sus
    MP3 y busca arte del sencillo (iTunes entity=song) para los temas sin imagen,
    con cache `.track-art-cache.json`. Detalle y gotchas: specs/03-caratulas-musica.md.
(g) CronJob archive-ingest (files/multimedia/archive-ingest.yaml), `verificado
    2026-12-26`: */10 * * * *, Forbid, startingDeadline 300, activeDeadline 1800,
    backoffLimit 0, ttl 3600, imagen python:3.12-alpine3.20, runAsUser/Group 1000,
    fsGroup 1000, readOnlyRootFilesystem true. Script autocontenido
    `files/multimedia/archive-ingest.py` entregado como ConfigMap `archive-ingest-script`
    (binaryData). Vigila `/data/amule/incoming`, `/data/torrents` (raíz),
    `/data/torrents/inbox` (directorio real creado por `init-media-dirs`) y
    `/data/media/movies` (rescate de comprimidos ya caídos en la biblioteca).
    Agrupa partes multi-archivo (`.rar`/`.r00`, `.part01.rar`, `.zip.001`), exige
    estabilidad (`STABLE_SECONDS=120`), extrae con 7zzs 26.06 oficial en `emptyDir`
    `/stage` (`sizeLimit 20Gi`), anidados hasta profundidad 2, omite cifrados y lo
    que exceda el límite; clasifica vídeo (series `SxxExxx` →
    `/data/media/tv/Serie/Season XX/`, películas → `/data/media/movies/Título (Año).ext`,
    subtítulos junto al vídeo) y audio (ID3v2→ID3v1→nombre/release →
    `/data/media/music/Artista/Álbum`), descarta NFO/SFV/muestras. Sólo tras mover
    todo con éxito borra el comprimido y sus partes y lanza inmediatamente
    `POST /Library/Refresh` (el auto-scan horario queda como red de seguridad).
    Los fallos de contenido conservan el original, avisan por Telegram
    (`http://telegram-bot.pods.svc:8080/notify`) y no fallan el Job; el estado de
    avisos en `/data/.archive-ingest-state.json` evita repetirlos.
    El initContainer cachea `7zzs 26.06` en `/data/.tools/7zzs-26.06` (PVC, sha256
    `2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e`) y lo
    copia a `/opt/tools` con un wrapper: el `7zip` 23.01 de Alpine NO abre los
    RAR/RAR5 reales del inbox. Pasada inmediata:
      kubectl -n multimedia create job --from=cronjob/archive-ingest ingest-manual
```

- **qBittorrent (torrent)**: WebUI `https://torrent.elarreglador.eu` (LAN `192.168.1.58:8080`) login `elarreglador` (`/config/qBittorrent/qBittorrent.conf`). Subida `.torrent`/magnet con `savepath=/data/torrents/movies` (todo a `movies` por decisión operativa; si se categoriza `tv` va a `/data/torrents/tv → /data/media/tv`). `DefaultSavePath=/data/torrents` pero el Job garantiza que `/data/torrents/movies` y `/tv` son symlinks a `/data/media`. No hay wizard `*arr`.
- **aMule (eDonkey/KAD)**: WebUI `https://amule.elarreglador.eu` (LAN `192.168.1.54:4711`) login `amule-secret` (`WEBUI_PWD`/`EC_PASSWORD` vía `AMULE_WEB_PWD`/`AMULE_EC_PWD` en `deploy-multimedia.sh`). `IncomingDir=/data/amule/incoming`, `TempDir=/data/amule/temp` (`amule.conf` o WebUI → Preferences). **No hay que tocar la WebUI**: los ficheros terminados caen en la raíz de `IncomingDir` y el CronJob `amule-inbox-router` los enruta y renombra (`verificado 2026-10-05`). Elegir a mano `movies` en el desplegable *«Carpeta de destino»* también funciona (el router ignora los symlinks), pero es innecesario. El escaneo es el mismo `jellyfin-auto-scan` que para qBittorrent.
- **Jellyfin**: `https://jellyfin.elarreglador.eu` (LAN `192.168.1.53:8096`), usuario `elarreglador` (admin), librerías `Películas` → `/data/media/movies`, `Series` → `/data/media/tv`, **`Música` → `/data/media/music`** y `Collections` (boxsets, en el propio config). Solo indexa `/data/media`. Las librerías las declara el Job `jellyfin-init-libraries` (`files/multimedia/jellyfin-libraries.yaml`) vía `POST /Library/VirtualFolders`: espera la API con el token del Secret, y si no hay ninguna librería sobre `/data/media/music` la crea; si ya existe, no hace nada (idempotente) y si el token es inválido **falla en voz alta**. `deploy-multimedia.sh` lo aplica tras el rollout de Jellyfin y tras `jellyfin-ensure-apikey`. **No editar `library.xml`**: Jellyfin ≥10.9 lo ignora y no existe tal fichero (verificado 2026-10-01).
- **Retirados (2026-08-29)**: cadena automática `Jellyseerr → Sonarr/Radarr → Prowlarr → FlareSolverr + es-badge` eliminada. `scripts/_retirado/multimedia-wizard.sh`, `multimedia-language.sh`/`multimedia-verify.sh` y manifiestos `files/multimedia/_retirado/...` conservados por histórico. No hay indexadores ni búsqueda automática.

#### Verificación (`verificado 2026-08-31`)

```bash
# Filesystem: el symlink hace el fichero visible al instante en ambos montajes
kubectl -n multimedia exec deploy/qbittorrent -- ls -l /data/torrents/movies   # movies -> /data/media/movies
kubectl -n multimedia exec deploy/jellyfin   -- ls -lh /data/media/movies/TEST_Video_Libre_2026-08-31.avi

# Catálogo: el Cron dispara el scan (o forzarlo)
kubectl -n multimedia create job jellyfin-auto-scan-manual --from=cronjob/jellyfin-auto-scan
kubectl -n multimedia wait --for=condition=complete job/jellyfin-auto-scan-manual --timeout=60s
kubectl -n multimedia logs job/jellyfin-auto-scan-manual  # → HTTP 204 Scan triggered

# Jellyfin indexa (BaseItems y API)
kubectl -n multimedia exec deploy/jellyfin -- sqlite3 /config/data/data/jellyfin.db "SELECT Name,Path FROM BaseItems WHERE Path LIKE '%TEST%'"
# o vía API (API key del Secret + cabecera Authorization: X-Emby-Token da 401 en Jellyfin 12)
KEY=$(kubectl -n multimedia get secret jellyfin-apikey -o jsonpath='{.data.token}' | base64 -d)
kubectl -n multimedia exec pod/multimedia-tools -- curl -s \
  -H "Authorization: MediaBrowser Token=$KEY, Client=cli, Device=cli, Version=1.0" \
  "http://jellyfin:8096/Items?Recursive=true&SearchTerm=TEST"  # → TotalRecordCount 1, MovieCount 3→2 tras rm + rescan

# Librerías reales declaradas (única fuente de verdad; library.xml no existe)
kubectl -n multimedia exec pod/multimedia-tools -- curl -s \
  -H "Authorization: MediaBrowser Token=$KEY, Client=cli, Device=cli, Version=1.0" \
  http://jellyfin:8096/Library/VirtualFolders   # → Collections, Música, Películas, Series

# Música: clasificación automática aMule → Artista/Álbum (sin esperar al schedule)
kubectl -n multimedia create job --from=cronjob/amule-music-organizer organizer-manual
kubectl -n multimedia wait --for=condition=complete job/organizer-manual --timeout=120s
kubectl -n multimedia logs job/organizer-manual        # → MOVIDO: <fichero> -> <Artista>/<Álbum> [tags|filename]
kubectl -n multimedia exec deploy/amule -- find /data/media/music

# Carátulas reales (sin esperar al schedule; 10,39 * * * *)
kubectl -n multimedia create job --from=cronjob/music-cover-art covers-manual
kubectl -n multimedia wait --for=condition=complete job/covers-manual --timeout=1800s
kubectl -n multimedia logs job/covers-manual | tail -1   # → Resumen: N carátulas, ...
kubectl -n multimedia exec deploy/jellyfin -- find /data/media/music -iname 'cover.*' | wc -l
# Álbumes con imagen: Limit=1000 imprescindible (sin Limit pagina; Limit=0 devuelve 0)
kubectl -n multimedia exec deploy/jellyfin -- curl -s \
  -H "Authorization: MediaBrowser Token=$KEY, Client=cli, Device=cli, Version=1.0" \
  --get --data-urlencode 'IncludeItemTypes=MusicAlbum' --data-urlencode 'Recursive=true' \
  --data-urlencode 'ImageTypes=Primary' --data-urlencode 'Limit=1000' \
  http://127.0.0.1:8096/Items    # → TotalRecordCount

# Reconciliar la librería de música (idempotente; falla en voz alta si el token es inválido)
kubectl -n multimedia delete job jellyfin-init-libraries --ignore-not-found
cat files/multimedia/jellyfin-libraries.yaml | kubectl apply -f -
kubectl -n multimedia wait --for=condition=complete job/jellyfin-init-libraries --timeout=360s
kubectl -n multimedia logs job/jellyfin-init-libraries

# Vídeo: enrutado + renombrado aMule → /data/media/movies (sin esperar al schedule)
kubectl -n multimedia create job --from=cronjob/amule-inbox-router router-manual
kubectl -n multimedia wait --for=condition=complete job/router-manual --timeout=120s
kubectl -n multimedia logs job/router-manual   # → MOVIDO: <release> -> Título (Año).ext
kubectl -n multimedia exec deploy/amule -- du -sh /data/amule/incoming   # → 5.0K = inbox drenado
```

Prueba de música (`verificado 2026-10-01`): `amule-music-organizer-manual-2` → `Complete 1/1 5s`, `MOVIDO: Elvis Presley - Jailhouse Rock.mp3 -> Elvis Presley/Unknown Album [tags]` y `MOVIDO: The Beatles - Yesterday.mp3 -> The Beatles/Unknown Album [filename]`, y `GET /Items?recursive=true&includeItemTypes=Audio,MusicAlbum,MusicArtist` → `6` ítems (`MusicArtist "Elvis Presley"`, `MusicArtist "The Beatles"`, `Audio "Jailhouse Rock"`, …). Detalle en `incidentes/20261001_jellyfin-musica-aMule.md`.

Prueba de carátulas (`verificado 2026-11-30`): antes **69/212** álbumes con imagen principal y **0** ficheros de imagen en disco; después **45** `cover.*` escritos y **81/212** álbumes con imagen, sin carátulas en disco pendientes de reconocer y sin temporales residuales. Caso comprobado: `ZZ Top/Eliminator` → `cover.jpg` de 112 856 B y APIC tipo 3 del mismo tamaño en `ZZTop - Sharp Dressed Man.mp3`, con `TPE1`/`TALB` intactos. Segunda pasada → `0 carátulas, 0 embebidos, 213 saltados` (idempotencia). MusicBrainz estuvo degradado (502/503, ~14 s/consulta) y el respaldo iTunes cubrió la mayoría; detalle en `specs/03-caratulas-musica.md`.

Extensión a nivel de canción (`verificado 2026-11-30`): el cliente Android/TV ve el
**listado de canciones**, y `/Items/<songId>/Images/Primary` daba 404 aunque el
álbum tuviera imagen. El Job propaga ahora la carátula del álbum a todos sus MP3
y, para los temas sin imagen, busca el **arte del sencillo** en iTunes (`entity=song`)
-incrustándolo sólo en ese fichero, nunca un `cover.jpg` de álbum. Con reconciliación
de APIC ya escritos y refresco dirigido (`imageRefreshMode=FullRefresh` +
`replaceAllImages=true`), las canciones con imagen pasaron de **34 propias / 99 con
alguna fuente** a **159 propias / 162 con alguna** (de 248). Quedan 86 sin imagen,
casi todas piezas clásicas de recopilatorio sin carátula de sencillo identificable;
se conserva el criterio «sólo carátulas reales». Cache adicional
`/data/media/.track-art-cache.json` y flag `ENABLE_SINGLE_ART`. Detalle en `specs/03-caratulas-musica.md`.

Prueba con fichero dummy 5 MiB `TEST_Video_Libre_2026-08-31.avi` (cabecera válida copiada de avi existente) creado en `/data/torrents/movies` vía `qbittorrent` pod: `MovieCount 2→3` y `TotalRecordCount 1` tras el `POST /Library/Refresh`; tras `rm` y nuevo scan `Total 0, MovieCount 2`.

Prueba de vídeo (`verificado 2026-10-05`): `amule-inbox-router-manual-1` → `Complete 1/1 4s`, `Resumen: 6 movidos, 0 saltados, 0 errores`, las seis releases de eDonKey convertidas a `Título (Año).ext` (nombres omitidos por privacidad); `du -sh /data/amule/incoming` → `5.0K`; `GET /Items?…&IncludeItemTypes=Movie` devuelve las seis con póster, ficha y año de TMDB. Disparo natural `29853080` → `0 movidos, 0 saltados, 0 errores` (idempotencia). Detalle en `incidentes/20261005_amule-peliculas-inbox.md`.

Prueba de comprimidos (`verificado 2026-12-26`): 20 tests unitarios en local (`python3 -m unittest discover -s tests -v`) y prueba funcional aislada en PVC (`/data/.tmp-archive-verify`, ya borrada) con 7 grupos: ZIP película+NFO → `The Matrix (1999).mkv` y NFO descartado, 7z serie → `Breaking Bad/Season 01/Breaking Bad - S01E02.mkv`, RAR5 real de Ana Belén → 15 MP3 por ID3, ZIP anidado → `Inception (2010).mkv`, `.zip.001/.002/.003` → `Dune Part Two (2024).mkv` y 3 partes borradas, corrupto/cifrado → error blando con original conservado y aviso idempotente. Prueba real contra el inbox (`archive-real-20261226120721`): `Resumen: 8 grupos, 8 extraídos, 113 movidos, 0 saltados, 0 errores, 8 borrados` y `REFRESH Jellyfin: HTTP 204` en 4m43s; los 8 RAR de música se clasificaron por ID3 en `/data/media/music/<Artista>/<Álbum>`. Permisos con UID real 1000 verificados (`W`) en `/data/media/{movies,tv,music}`, `/data/amule/incoming`, `/data/torrents` y `/data/torrents/inbox`.

> **qBittorrent no necesita router.** qBittorrent escribe en `/data/torrents/movies`, que ya es un symlink a `/data/media/movies`, así que el fichero llega a la biblioteca sin ningún paso intermedio. El router de aMule existe únicamente porque `IncomingDir` **no** puede ser un symlink a la biblioteca sin romper la semántica de «descargas terminadas» de aMule. Para comprimidos, conviene elegir `inbox` como carpeta de destino en qBittorrent (directorio real creado por `init-media-dirs`) para que no caigan en `/data/media/movies`; si ya cayeron, `archive-ingest` los rescata igualmente.

### Estado y notas

- **Jellyfin**: primer usuario `elarreglador` (admin) con librerías `Movies` (id `f137a2dd...`) → `/data/media/movies` y `TV Shows` (id `767bff...`) → `/data/media/tv` (verificado 2026-08-15).
- **qBittorrent**: login WebUI `forms` user `elarreglador` (configurado en `/config/qBittorrent/qBittorrent.conf`); `save_path=/data/torrents`, `temp_path` opcional. Backup en `/config`.
- **aMule**: `amuled` + `amuleweb` (4711). Credenciales en Secret `amule-secret` (`WEBUI_PWD`/`EC_PASSWORD`) vía `AMULE_WEB_PWD`/`AMULE_EC_PWD` en `deploy-multimedia.sh` (nunca en repo). Config `amule.conf` en `/home/amule/.aMule`; `IncomingDir`/`TempDir` apuntan a `/data/amule/{incoming,temp}`. Retirados es-badge/Jellyseerr (ver `_retirado/`).
- **Límites P2P para priorizar Jellyfin** (`verificado 2026-09-01`, fibra DIGI medida ~600 Mbit/s simétricos `01-Network.md#ancho-de-banda-y-límites-p2p-para-priorizar-multimedia`): **1/3 del ancho para P2P (200 Mbit/s), 2/3 libres (400 Mbit/s) para `jellyfin 192.168.1.53:8096`**. qBittorrent `19500 KiB/s down/up` (`19968000 B/s`, `Session\GlobalDLSpeedLimit=19500` modo 0, antes `5 KiB/s` modo 1 cerrado) y aMule `MaxDownload=4880 / MaxUpload=4880` (40 Mbit/s, antes `0` ilimitado). Total P2P 200 Mbit/s = 33% del total. Verificado `curl qbittorrent:8080/api/v2/transfer/info → 19968000` y `amule.conf → 4880` tras `rollout restart`.
- **Jellyfin auto-scan**: `CronJob jellyfin-auto-scan` `0 * * * *` `Forbid` → `POST http://jellyfin:8096/Library/Refresh` con API key (`Secret jellyfin-apikey`, gitignored); garantizado de forma idempotente por `scripts/deploy-multimedia.sh:69-142` (genera `Secret` con `openssl rand -hex 16` si no existe y `Job jellyfin-ensure-apikey` con `sqlite` `INSERT OR IGNORE` sobre `jellyfin-config`). Verificado 2026-08-31 (`HTTP 204`, `MovieCount 2→3→2`, `TotalRecordCount 1→0`).
- **aMule: enrutado del inbox** (`verificado 2026-10-05`, `incidentes/20261005_amule-peliculas-inbox.md`): `CronJob amule-inbox-router` `*/10 * * * *` `Forbid` `runAsUser 1000` mueve el vídeo suelto de la raíz de `/data/amule/incoming` a `/data/media/movies` y lo renombra a `Título (Año).ext`; `CronJob amule-music-organizer` `*/29 * * * *` hace lo propio con el audio hacia `/data/media/music`. **Motivo**: la WebUI de aMule deja las descargas terminadas en `IncomingDir` (la raíz) porque su desplegable *«Carpeta de destino»* viene por defecto en ese valor, y nada las movía — el escaneo automático completaba con `HTTP 204` y aun así las películas eran invisibles. **Salud del pipeline**: `kubectl -n multimedia exec deploy/amule -- du -sh /data/amule/incoming` debe dar `5.0K`; si crece, el router ha dejado de funcionar aunque `jellyfin-auto-scan` siga en verde.
- **Comprimidos: `archive-ingest`** (`verificado 2026-12-26`, detalle en (g) arriba): vigila los inboxes y rescate, descomprime con `7zzs 26.06` cacheado en el PVC, clasifica a Películas/Series/Música y borra el original **sólo** tras mover todo con éxito; falla blando con aviso Telegram. Comprobación rápida: `kubectl -n multimedia get cronjob archive-ingest` (`*/10`, `SUSPEND=False`) y `kubectl -n multimedia logs job/archive-ingest-<ts>`. Depende de `init-media-dirs` para `/data/torrents/inbox` y de `/data/.init-media-dirs-permissions-v1` (marcador que evita `chown -R` recursivo sobre 400 GiB en cada despliegue).
- **qBittorrent P2P expuesto**: `TCP/UDP 6881` externo via DV0 → D1 → NodePort `31681` (ver [01-Network.md](./01-Network.md)). Cadena `scripts/multimedia-expose-torrent.sh` (stream nginx en DV0 + proxies LXC `proxytorrent`/`proxytorrentudp`). TCP+UDP verificados 2026-08-16 (`nc -zv 82.223.50.169 6881` OK, DHT `find_node` 297 B, `connection_status: connected`).
- **aMule P2P expuesto**: `4662/TCP 4672/UDP 4665/UDP` externo via DV0 → D1 → NodePorts `31682-31684` (ver `scripts/amule-expose-p2p.sh`). Ingress WebUI `amule.elarreglador.eu` (4711) con login; P2P requiere `scripts/amule-expose-p2p.sh` (proxies LXC `proxyamule*` + `stream.conf.d/amule.conf`).

- **Backups**: `files/backup-multimedia.sh` (tar de `/config` o `/home/amule/.aMule`) desde `install-multimedia-backup.sh`, cron `0 2 * * *` en ambos masters → `/backup/multimedia/`. Rotación 30 por app + copia al peer. Parametriza `CFG` por app (`/config` para qB/Jellyfin, `/home/amule/.aMule` para aMule) + snapshot sqlite si hay `sqlite3` en el pod.
- **Jellyfin móvil con paracaídas** (`verificado 2026-09-06`, `incidentes/20260906_jellyfin-lentitud.md`): `Deployment jellyfin` `files/multimedia/jellyfin.yaml:36` `requests 1 CPU/1Gi limits 1500m/3Gi`, probes vigentes `timeout 5s period 15s failure 6` (`startup 36 liveness 60s`, `verificado 2026-09-06`; histórico `timeout 1s period 10s failure 3` hasta 2026-08-20, causa de `137 Error` sobre NFS), `emptyDir 1Gi` en `/config/cache`, `initContainer restore` (`alpine:3.19`, `subPath: backup/jellyfin`) y `PVC jellyfin-config-local 2Gi RWO local-static` (`files/multimedia/storage-local-jellyfin.yaml:11` `/srv/k8s-local/jellyfin` `k8s-worker-1/2` `Retain`). `CronJob jellyfin-db-backup` `0 3 * * 1,4` lunes/jueves 03:00 recortado (`data/data + *.xml/json`, sin `metadata 641M` ni `cache`, `2.5M` verificado) → `/backup/jellyfin` sobre `media-data` (`458G 343G 97G 79%`) `latest.tgz` + `find -mtime +60` (16 copias ≈128M, 2 meses; desfasado de `mariadb-backup 0 3 * * *` ver MariaDB). `Startup 0:00:22` (antes `0:01:12`), `io.pressure 0.00` (antes `0.60`), `curl https://jellyfin.elarreglador.eu → 302→200`.



- **IPs propias en LAN vía MetalLB** (`verificado 2026-08-16`, **actualizado 2026-08-29**): MetalLB v0.14.9 pool `dlab-lan` `192.168.1.50–192.168.1.64` (`files/metallb/config-dlab.yaml:8`). Estado simplificado: `.50` landing, `.51` grafana, `.52` nodered, `.53` jellyfin, `.54` amule, `.55` amule-p2p, `.58` qB WebUI, `.59` qB-torrent (NodePort `31681`), `.60` rtl-sdr (`LoadBalancer 192.168.1.60` + `NodePort 31234` conservado para cadena externa, `files/sdr/sdr.yaml:73`). **Liberadas** `.56`/.57 (antes radarr/prowlarr) y `.54` reasignada de jellyseerr a amule; `.55` reasignada de sonarr a amule-p2p. MariaDB sigue ClusterIP.
- **Gotcha ruteo asimétrico + IPs LAN**: cada host físico **no alcanza las IP propias de sus propios LXC** (D1 no ve `.52`, `.55`, `.58`, `.59`, `.60`; D2 no ve `.50`, `.51`, `.53`, `.54`), mismo motivo en `01-Network.md`. Desde otro equipo LAN todas responden.
- **Gotcha SQLite sobre NFS (histórico 2026-08-20, ya no aplica)** (`verificado 2026-08-20`): los *arr (.NET `busytimeout=100`/`synchronous=FULL`) sobre Gluster-HDD Replicate 1×2 sufrían `fsync ~66 ms` en HDD replicado (`README-TECH.md:1045`) → crash-loop Sonarr; se revirtieron a `local-static`. **Probes históricas** `timeout 1s period 10s failure 3` (`files/multimedia/jellyfin.yaml:56` histórico) agravaban el `137 Error`; vigentes `timeout 5s period 15s failure 6` (`verificado 2026-09-06`). Al simplificar el stack (2026-08-29) se retiraron por completo; historial en `files/multimedia/_retirado/` y git log.
- **Failover MetalLB verificado** (`verificado 2026-08-16`): `cordon k8s-worker-2; delete pod grafana` → re-sched a worker-1 manteniendo `.51` (re-ARP). Aplicable a servicios sin `nodeSelector`.
- **Movilidad + masters blindados** (`verificado 2026-08-20`, **actualizado 2026-09-06**): masters con taint `NoSchedule`. `qBittorrent/aMule` 100 % móviles (`eu.elarreglador/worker=true` sobre `nfs-storage-v4`). Jellyfin móvil con paracaídas: `local-static` (`/srv/k8s-local/jellyfin` `k8s-worker-1` `Bound`, `k8s-worker-2` `Available`) + `emptyDir` + `backup lunes/jueves` + `restore`; failover a `k8s-worker-2` requiere borrar `PVC jellyfin-config-local` (`Retain` → `Released`) y `restore` desde `latest.tgz` (RPO 3-4d). Anclado solo `rtl-sdr` (`eu.elarreglador/sdr=true`). `Ver incidentes/20260906_jellyfin-lentitud.md`.

---

- **Jellyfin con aceleración por hardware VAAPI** (`verificado 2026-10-15`, SPEC 02 en `specs/02-vaapi-jellyfin-gpu.md`): el pod reserva `resources.limits: gpu.intel.com/i915: 1`, que publica el DaemonSet `intel-gpu-plugin` (`files/multimedia/intel-gpu-plugin.yaml`, imagen `intel/intel-gpu-plugin:0.37.1` en `kube-system`, `nodeSelector` a workers). **Sin `hostPath` ni `privileged` en el pod**: el privilegio queda en el DaemonSet de `kube-system`, y el namespace `multimedia` sigue en PodSecurity `baseline`. Requiere dos dispositivos LXD en `k8s-worker-1` y `k8s-worker-2` (device `gpu gid=44` para `/dev/dri`, y `disk` readonly para `/sys/class/drm`): los aplica `scripts/jellyfin-gpu-passthrough.sh`, idempotente, desde cualquier miembro del cluster. El Job `jellyfin-vaapi` (`files/multimedia/jellyfin-vaapi.yaml`) escribe `EncodingOptions` en `jellyfin.db` por API autenticado como administrador (Secret `jellyfin-admin`, origen `info_sensible/jellyfin-admin.env`, gitignored) y **verifica contra `/config/encoding.xml`**, porque en Jellyfin 12 el `GET /System/Configuration` no devuelve esa sección. Medido: benchmark de la misma cadena que iba a `0,211x` → **`3,96x`** con `h264_vaapi`. **Tres avisos reales de Jellyfin 12.2.0**, que devuelve `204` pero **descarta en silencio**: `EnableTonemapping`/`EnableVppTonemapping` se quedan en `false` (`vainfo` no lista `VAProcFilter`), `HardwareDecodingCodecs` no acepta `hevc`, y `TonemappingMode` vuelve a `auto`. Consecuencia: el SDR transcodifica íntegro por hardware; el HEVC 10-bit se decodificaría por software y solo el encode iría a la GPU. Detalle en la spec.

## Stack de monitorización: kube-prometheus-stack

- **Helm release**: `kube-prometheus-stack` (chart v88.0.1), namespace `monitoring`.
- **Prometheus operator**: v0.93.0.
- **Values**: el fichero `/root/values-monitoring.yaml` **ya no existe** en k8s-master-1 ni en k8s-master-2 (verificado 2026-08-18). Se usó en la instalación original para pasar el `adminPassword` de Grafana, pero hoy la password efectiva de admin es la del Secret `kube-prometheus-stack-grafana` en `monitoring` (efímero, ver abajo). El chart sigue gestionado por helm; si algún día se reinstala, habría que reconstruir el values con `grafana.grafana.ini` y `adminPassword`.
- **Actualizar config**: hoy la configuración viva vive en el ConfigMap `kube-prometheus-stack-grafana` (`grafana.ini`), el Secret `kube-prometheus-stack-grafana` (admin) y los ConfigMaps de dashboards/datasources (sidecar kiwigrid). Cambios puntuales se aplican con `kubectl`; el mecanismo completo de helm upgrade exigiría reconstruir `values-monitoring.yaml` (ya no existe, ver arriba).

### Resumen de workloads

| App | Workload | Réplicas | Imagen | Servicio (ClusterIP) | Puertos |
|-----|----------|----------|--------|-----------------------|---------|
| Grafana | Deployment `kube-prometheus-stack-grafana` | 1 | grafana/grafana:13.1.1 + 2× kiwigrid/k8s-sidecar:2.10.0 (dashboards y datasources) | `kube-prometheus-stack-grafana` | 80 |
| Prometheus | StatefulSet `prometheus-kube-prometheus-stack-prometheus` | 1 | quay.io/prometheus/prometheus:v3.13.2 + prometheus-config-reloader v0.93.0 | `kube-prometheus-stack-prometheus` (9090/8080) | 9090 |
| AlertManager | StatefulSet `alertmanager-kube-prometheus-stack-alertmanager` | 1 | quay.io/prometheus/alertmanager:v0.33.1 + config-reloader | `kube-prometheus-stack-alertmanager` (9093/8080) | 9093 |
| kube-state-metrics | Deployment `kube-prometheus-stack-kube-state-metrics` | 1 | registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.19.1 | `kube-prometheus-stack-kube-state-metrics` | 8080 |
| Prometheus operator | Deployment `kube-prometheus-stack-operator` | 1 | quay.io/prometheus-operator/prometheus-operator:v0.93.0 | `kube-prometheus-stack-operator` | 443 |
| node-exporter | DaemonSet `kube-prometheus-stack-prometheus-node-exporter` | 1 por nodo (4) | quay.io/prometheus/node-exporter:v1.12.1 | `kube-prometheus-stack-prometheus-node-exporter` | 9100 |

---

## Grafana

- **URL pública**: `https://grafana.elarreglador.eu` (Ingress `grafana` en `monitoring`).
- **Acceso**: solo login propio de Grafana. **Sin** basic-auth web ni anonymous. La página de login es pública. Usuarios (las credenciales concretas no van a este repo público):
  - `elarreglador` — uso diario, **rol Admin en la org 1 + Grafana Admin global**. Garantizado por `scripts/grafana-user.sh` (idempotente; passwords en `info_sensible/grafana-user.env`, gitignored).
  - `admin` — mantenimiento; password en el Secret `kube-prometheus-stack-grafana` (`admin-password`, base64). Al ser el storage efímero, si se pierde se resetea vía `kubectl` (patch del Secret + `rollout restart`) o con la CLI de Grafana.
- **Nota de automatización**: el endpoint `POST /api/login` de Grafana 13 espera JSON y aplica *rate limiting* por IP tras varios intentos fallidos (~10 min). En scripts es más fiable autenticar con **Basic Auth** (`curl -u user:pass .../api/user`) que con el login por form.
- **Ingress** (`files/monitoring/grafana-ingress.yaml`): TLS con cert-manager (secret `grafana-elarreglador-eu-tls`), `force-ssl-redirect: true`, sin anotaciones de auth.
- **grafana.ini** (vía `grafana.grafana.ini` en los values):
  - `server.root_url = https://grafana.elarreglador.eu/` + `server.domain = grafana.elarreglador.eu` — **obligatorio** detrás del proxy TLS; sin ellos el frontend recibe `appUrl=http://localhost:3000/` y la sesión se pierde al navegar (login en cada página).
  - `security.cookie_secure = true` + `security.cookie_samesite = lax` — cookie de sesión solo por HTTPS.
- **Almacenamiento**: efímero (`persistence.enabled: false`). Tras reiniciar el pod se pierden cambios de UI no provisionados **y los usuarios** (incluidos los **public dashboards**, ver más abajo). Para re-garantizar `elarreglador` tras una recreación: `./scripts/grafana-user.sh` (lee las credenciales de `info_sensible/grafana-user.env`).
- **Dashboard provisionado «Sistema D-Lab»** (`files/monitoring/grafana-dashboard-sistema-dlab.yaml`, ConfigMap `grafana-dashboard-sistema-dlab` en `monitoring` con label `grafana_dashboard: "1"`): **11 paneles (verificado 2026-09-08) — 7 tarjetas stat de CPU%/iowait%/RAM% + 4 de almacenamiento**, ventana fija `now-24h` (`refresh 1m`, `uid sistema-dlab`, `editable false`). **CPU%/RAM% (7, `thresholds 60/85`):** DV0 `w24 h5 y:0` (job `dv0-host` `host="dv0"`) + filas `y:5` (D1 Host `job host-node host=d1` + `k8s-master-1 192.168.1.21:9100` + `k8s-worker-1 192.168.1.31:9100`) y `y:10` (D2 Host `host-node host=d2` + `k8s-master-2 192.168.1.22:9100` + `k8s-worker-2 192.168.1.32:9100`), 3× `w8 h5` por fila. PromQL CPU `100 - (avg by (host|instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) + avg by (host|instance) (rate(node_cpu_seconds_total{mode="iowait"}[5m])))*100` (verificado 2026-09-08 D2 Host 17.8% + iowait 82.1% vs 100% anterior), `avg by (host|instance) (rate(node_cpu_seconds_total{mode="iowait"}[5m]))*100` y `100*(1 - node_memory_MemAvailable_bytes/node_memory_MemTotal_bytes)` (3 series por tarjeta: `CPU`/`iowait`/`RAM`, `refId` `A`/`B`/`C`). **Incidente iowait D2 (2026-09-08, `incidentes/20260908_grafana-cpu-iowait.md`):** la fórmula histórica contaba `iowait` como ocupado; D2 mostraba 100% con `load 12` `pressure io some 99%` `wa 89%` pero `sda %util 0.8%`. Causa: `folio_wait_writeback` → `nfs_getattr` bloqueado 122s en `du/ls` sobre `/data/media/movies` (PVC `media-data` VIP `192.168.1.30` Gluster replica HDD `fsync ~66ms`). **Almacenamiento (4, layout 2×2 `w12` `y:15→25`):** `id 8` bargauge `media-data 400Gi` `h:3 w:12 x:0 y:15` `unit percent` `thresholds 75 amarillo / 90 rojo` `displayMode gradient horizontal`; `id 10` `Tráfico PVC 400Gi` `h:7 w:12 x:0 y:18` `unit binBps` `palette-classic`; `id 9` `Tráfico sda worker-1` `h:5 w:12 x:12 y:15` e `id 11` `Tráfico sda worker-2` `h:5 w:12 x:12 y:20` (`rate(node_disk_read|written_bytes_total{device="sda",job="node-exporter",instance="192.168.1.3[12]:9100"}[5m])` per-worker, `sum(rate(...))` para PVC agregado `Lectura/Escritura PVC 400Gi`). **Gotcha `kubelet_volume_stats_*` (verificado 2026-08-31):** `kubelet_volume_stats_used_bytes{namespace="multimedia",persistentvolumeclaim="media-data"}` y `capacity` devuelven `vector []` para NFS (`nfs-subdir-external-provisioner` no expone volume-stats); se usa aproximación fiel del brick `100*(1 - node_filesystem_avail_bytes{mountpoint="/mnt/data",fstype="ext4",job="node-exporter",instance="192.168.1.31:9100"} / node_filesystem_size_bytes{…})` (sda1, único uso del disco). El sidecar kiwigrid re-provisiona al aplicar el CM; `kubectl logs deploy/kube-prometheus-stack-grafana -c grafana-sc-dashboard` → `Writing /tmp/dashboards/sistema-dlab.json` `reload 200`.
- **Monitorización de hosts D1/D2** (fuente del job `host-node`): ServiceMonitor + Service/Endpoints versionados en `files/monitoring/host-node.yaml` (replica del objeto vivo en el cluster). D2 se scrapea directo en `192.168.1.12:9100`; D1 vía relay socat en `192.168.1.12:19100`. El relabeling añade `host="d1"`/`host="d2"`.
- **Monitorización de DV0** (`verificado 2026-08-18`): node_exporter v1.12.1 instalado en DV0 (binario en `/usr/local/bin`, unit systemd `node-exporter.service`) escuchando solo en la IP del túnel `10.8.0.1:9100` (sin firewall; no expuesto a internet). Al no estar DV0 en la LAN, se scrapea vía un segundo relay socat en D2 (`TCP4-LISTEN:19200 → TCP4:10.8.0.1:9100`, unit `node-exporter-relay-dv0`); Service + Endpoints + ServiceMonitor en `files/monitoring/dv0-host.yaml` con relabeling `host="dv0"`. D2 responde `ping 10.8.0.1` (túnel WG activo).
- **Public dashboard de la landing** (`verificado 2026-08-18`, **ampliado 2026-08-31** a 11 paneles): el dashboard «Sistema D-Lab» se expone sin login para incrustarlo en la landing (sección *Monitorización en vivo*, ahora con 4 paneles de almacenamiento: gauge 400Gi `75/90` + tráfico PVC agregado `h7` + sda worker-1/2 `h5` `w12` 24h). En el grafana.ini se añadieron `security.allow_embedding = true` (sin `X-Frame-Options`) y el feature toggle `publicDashboards`. El registro del public dashboard es **efímero** (se pierde al recrear el pod): lo garantiza `scripts/ensure-public-dashboard.sh` (idempotente; guarda la URL en `info_sensible/public-dashboard.env`, gitignored). **Ojo Grafana 13**: la ruta pública usa **guion** — `https://grafana.elarreglador.eu/public-dashboards/<token>`; la variante con barra (`/public/dashboards/`) cae en el handler de assets y responde 302 a `/login`. **Gotcha ventana temporal**: el public dashboard se creó con `timeSelectionEnabled=false`, así que **ignora los `from`/`to` de la URL del iframe** y muestra el rango guardado del dashboard (`time from now-24h` en `sistema-dlab.json`, verificado 2026-08-31 `max y+h 25`). Para cambiar la ventana se edita `"time"` en `files/monitoring/grafana-dashboard-sistema-dlab.yaml` y se reaplica el ConfigMap (el sidecar re-provisiona; el registro público se conserva). La landing embebe con `__PUBLIC_DASHBOARD_URL__?theme=dark&from=now-24h&to=now` resuelto por `scripts/deploy-landing.sh` y muestra `height 1050px` (`files/landing/styles.css:496`, `v=20260831g`, `aspect-ratio 24/14`) — verificado `curl 200` y `public-dashboards/<token> 200`.
- **Recursos**: requests 100m/200Mi, limits 500m/512Mi.
- **Ojo Grafana 13**: el endpoint `POST /login` espera **JSON** (`Content-Type: application/json`, cuerpo `{"user":"...","password":"..."}`), no form-urlencoded. Afecta a la automatización con curl, no al navegador.
- **Datos de los paneles**: Grafana **consulta** a Prometheus y AlertManager (no al revés: Prometheus recolecta y almacena; Grafana hace las consultas cuando pinta un panel). Datasources definidos en el ConfigMap `kube-prometheus-stack-grafana-datasource` (montado por el sidecar kiwigrid):
  - `Prometheus` (default, `access: proxy`): `http://kube-prometheus-stack-prometheus.monitoring:9090/` — cada panel lanza queries PromQL.
  - `Alertmanager`: `http://kube-prometheus-stack-alertmanager.monitoring:9093/` — para visualizar alertas en paneles.
  - Ambas son ClusterIP internas (`:9090` y `:9093`), comunicación pod↔pod por la red del cluster; **no** necesitan dominio público. **Paneles de almacenamiento (verificado 2026-08-31):** gauge PVC `100*(1 - node_filesystem_avail_bytes{mountpoint="/mnt/data",fstype="ext4",job="node-exporter",instance="192.168.1.31:9100"} / node_filesystem_size_bytes{…})` (`percent`, `75/90`); tráfico PVC agregado `sum(rate(node_disk_read|written_bytes_total{device="sda",instance=~"192.168.1.3[12]:9100"}[5m]))` (`binBps` → MiB/s) y per-worker `rate(node_disk_read|written_bytes_total{device="sda",instance="192.168.1.31:9100"}[5m])` / `.32:9100`.

## Prometheus

- **Retention**: 6 días (`prometheusSpec.retention`).
- **Almacenamiento TSDB**: efímero (`emptyDir`). No soporta reinicio de nodo: los datos históricos se pierden (decisión por la incidencia con el PVC NFS).
- **Recursos**: requests 500m/600Mi, limits 1 CPU/2Gi.
- **Servicios**: `kube-prometheus-stack-prometheus` (9090) y `prometheus-operated` (headless). **Sin ingress** → no expuesto públicamente; acceso interno vía port-forward.
- **Nota almacenamiento (verificado 2026-08-31):** el dashboard de almacenamiento no usa `kubelet_volume_stats_*` (vacío para NFS, ver Grafana), sino `node-exporter` `node_filesystem_avail/size_bytes{mountpoint="/mnt/data"}` y `node_disk_read|written_bytes_total{device="sda"}` (ver sección Grafana para PromQL exactas).

## AlertManager

- **Servicios**: `kube-prometheus-stack-alertmanager` (9093/8080) y `alertmanager-operated` (headless). **Sin ingress**.
- **Recursos**: requests 100m/100Mi, limits 200m/256Mi.
- **Almacenamiento DB**: `emptyDir` en el StatefulSet actual, pese a que los values declaran `persistentVolume.enabled: true` (storageClass `nfs-storage`, 2Gi). Motivo: los `volumeClaimTemplates` de un StatefulSet son **inmutables**; el sts se creó sin PVC durante la incidencia NFS y un `helm upgrade` no lo añade. Para migrar a PVC habría que recrear el StatefulSet.

## Observabilidad auxiliar

- **node-exporter de hosts (D1/D2)**: Service headless `host-node` (9100/19100) + Endpoints manuales + ServiceMonitor `host-node`. D2 se scrapea directo (`:9100`); D1 vía relay socat en D2 (`TCP4-LISTEN:19100 → TCP4:192.168.1.11:9100`, servicio systemd `node-exporter-relay-d1`). Los containers LXD usan macvlan y no alcanzan a su propio host. Provee además `node_filesystem_*` (`/mnt/data`) y `node_disk_*` (`sda`) para el dashboard de almacenamiento (ver Grafana).
- **node-exporter de DV0**: relay socat en D2 (`TCP4-LISTEN:19200 → TCP4:10.8.0.1:9100`, servicio systemd `node-exporter-relay-dv0`) + Service/Endpoints/ServiceMonitor `dv0-host` (ver arriba).
- **node-exporter de workers (sda)**: DaemonSet `kube-prometheus-stack-prometheus-node-exporter` en `k8s-worker-1/2` (`192.168.1.31:9100` / `.32:9100`) expone `node_filesystem_size/avail_bytes{mountpoint="/mnt/data"}` (sda1, 491105460224) y `node_disk_read|written_bytes_total{device="sda"}` usados por los 4 paneles de almacenamiento (`w12 h3/h5/h7`, 24h).
- **ServiceMonitor cert-manager**: Service `cert-manager:9402` en namespace `cert-manager`.
- **PrometheusRule `alertas-personalizadas`** (grupo `host-alertas`, fuente `files/monitoring/alertas-personalizadas.yaml`, `verificado 2026-09-08`): `HostDown`, `ClusterNodeNotReady`, `DiskPressureHost` (>85% **solo `/mnt/data`**, no snaps/tmp; `summary` con `{{ $labels.instance }}` y `{{ $value }}`), `CertificateExpiring` (<30 días). Antes vigilaba todo `fstype!~tmpfs|overlay...` → 10 alertas idénticas por snaps `fuse.snapfuse` (`/snap/*` al 100%).
- **Aviso de reinicios por Telegram** (`verificado 2026-11-29`): regla `PodRestarted` en `files/monitoring/alertas-personalizadas.yaml` — `increase(kube_pod_container_status_restarts_total{namespace!~"kube-system|kube-flannel|metallb-system|monitoring|projects"}[5m]) > 0`, **sin `for`** (aviso inmediato; se resuelve solo a los 5m) — porque `KubePodCrashLooping` del chart exige 15 min seguidos en `CrashLoopBackOff` y **no detectó** los 11 `OOMKilled` del pod de opencode en 19 h. Ruta dedicada en `alertmanager-config.yaml` con `group_by: ["alertname","namespace","pod"]`, `group_wait 30s` y receptor `telegram-pod-restart` con `send_resolved: false` (un mensaje por reinicio, sin el `✅`; reinicios separados por **<2 min se agrupan** por `group_interval`, anti-spam deliberado en un crash-loop): el dedup del bot usa `instance`, que es el endpoint de kube-state-metrics y **no** el pod, así que sin `group_by` dos pods del mismo lote se fusionarían. Excluidos `kube-system`, `kube-flannel`, `metallb-system`, `monitoring` y `projects` — concentraban casi todos los **16,5 reinicios/24 h** medidos (`sum(increase(kube_pod_container_status_restarts_total[24h]))`). Verificado: `GET /api/v1/rules` → `"name":"PodRestarted"`, `GET /api/v2/status` → config recargada sin errores tras `./scripts/patch-alertmanager.sh`, y `POST /alert` sintético → `{"ok":true,"message_id":5218,"alerts":1,"skipped":[]}` (un mensaje real en Telegram).

## Node-RED

- **URL pública**: `https://nodered.elarreglador.eu` (Ingress `nodered` en namespace `pods`).
- **IP LAN** (`verificado 2026-08-16`): `192.168.1.52:1880` (LoadBalancer via MetalLB, `externalTrafficPolicy: Local`).
- **Imagen**: `nodered/node-red:5.0.4` (Node.js 24), puerto 1880. Deployment 1 réplica en `pods`.
- **Login propio de Node-RED** (usuario `elarreglador`): definido en `settings.js` (`adminAuth` con hash bcrypt) montado desde el Secret `nodered-settings` (Opaque, gitignored — se genera en despliegue). **Sin** basic-auth web ni anonymous. Segundo usuario `opencode` con `flows.read`+`flows.write`, sin `*` ni `nodes.*`, para la skill `nodered-admin`.
- **Skill `nodered-admin`** (`files/opencode/skills/nodered-admin/SKILL.md`, SPEC `specs/04-opencode-nodered-admin.md`): `list/get/create/update/delete/sync-full` vía `http://nodered.pods.svc:1880`, Admin API `GET/POST /flow`, `GET/PUT/DELETE /flow/:id`, `GET/POST /flows`, `Node-RED-API-Version: v2`, `rev`, `Node-RED-Deployment-Type`; token `POST /auth/token` + `POST /auth/revoke`, scope `flows.read flows.write`, sin `POST /nodes`/`PUT /nodes`/`DELETE /nodes`/`POST /flows/state`. En el pod OpenCode se puede usar `execute` Code Mode (`fetch`) o el helper con `node`; herramientas típicas (`node`, `python`, `jq`, `curl`, `nc`, `wget`, `socat`, compiladores, etc.) persistentes en `/home/opencode/.local/tools` sobre PVC; BusyBox `wget` no soporta `PUT`/`DELETE`. `scripts/nodered-admin.mjs` sin dependencias queda montada read-only como referencia (Node 24). Confirmación explícita para `delete`, `sync-full`, `full`, `reload`, backup sanitizado, no secretos. `nodered-agent-auth` Secret `NODERED_ADMIN_PASSWORD`, `NODERED_ADMIN_URL`, `NODERED_ADMIN_USERNAME=opencode`; no K8s API, no `kubectl`, no `kubectl exec`, no `info_sensible`, no `credentials.json`, no `nodered-settings`.
- **Secretos**: hashes bcrypt `__ADMIN_HASH__` + `__OPENCODE_ADMIN_HASH__`, `credentialSecret`, `NODERED_ADMIN_PASSWORD`, no versionados. `credentialSecret` **se preserva** si existe; no se regenera; no se imprime. Ver `scripts/deploy-nodered.sh`.
- **Almacenamiento**: PVC `nodered-data` (5Gi, RWO, `nfs-storage` v3, sin locks — flows JSON, `nfs-storage-v4` innecesario) montado en `/data` (flows, credenciales y contextos persistentes). Ver matriz SC en `README-TECH.md#fase-8--almacenamiento-persistente-distribuido`.
- **Ingress** (`files/nodered/ingress.yaml`): TLS con cert-manager (Certificate `nodered-elarreglador-eu` → secret `nodered-elarreglador-eu-tls`), `force-ssl-redirect: true`. Certificate versionado en `files/nodered/certificate.yaml`.
- **NetworkPolicy** (`files/nodered/networkpolicy.yaml`): permite tráfico desde ingress-nginx (1880), egress DNS y salida a Internet (para instalar nodos del palette). Añade ingress `opencode/opencode → pods/nodered:1880`; no abre Kubernetes ni otros pods.
- **Recursos**: requests 100m/256Mi, limits 500m/512Mi.
- **Despliegue**: `NODERED_PASSWORD=<clave> NODERED_OPENCODE_PASSWORD=<clave-opencode> ./scripts/deploy-nodered.sh` (claves solo en entorno; hashes bcrypt con python3-bcrypt sin escribirlas en disco; `credentialSecret` preservado).

## Radio SDR remota (rtl_tcp)

- **Acceso público**: `sdr.elarreglador.eu:1234` (TCP) — servidor `rtl_tcp` (verificado 2026-08-14: cabecera DongleInfo `RTL0` en el extremo público). **Sin autenticación**: cualquiera con el host:puerto puede sintonizar; **un solo cliente a la vez** (comportamiento nativo de rtl_tcp; el segundo queda a la espera hasta que el primero desconecte).
- **Hardware**: dongle RTL-SDR v3 (USB `0bda:2838`) + upconverter Nooelec Ham It Up (+125 MHz), conectados en D1. El upconverter permite un rango útil de ~25 MHz a 1700 MHz (con la conversión +125 MHz activa, la recepción HF efectiva es ~0,1–30 MHz).
- **Workload**: Deployment `rtl-sdr` (1 réplica, imagen `skl256/rtl_tcp`, namespace `pods`), **privilegiado** y anclado a **k8s-worker-1** con `nodeSelector` (`eu.elarreglador/sdr=true`). Monta por `hostPath` el directorio `/dev/bus/usb` del nodo (el dongle se pasa al contenedor LXC k8s-worker-1 con un device `usb` de LXD). Sin PVC (stateless).
- **Service**: `rtl-sdr` (`files/sdr/sdr.yaml:73`), `type: LoadBalancer` `192.168.1.60:1234` (`externalTrafficPolicy: Local`) + `NodePort 1234 → 31234/TCP` conservado para la cadena externa `DV0 (nginx stream 1234) → D1 LXC proxyrtlsdr 10.8.0.11:1234 → 127.0.0.1:31234` (ver Cadena de acceso y `01-Network.md#radio-sdr-remota-rtl_tcp`). Las probes son `exec` (`pgrep rtl_tcp`) a propósito: una probe `tcpSocket` al 1234 consumiría el slot del único cliente.
- **Recursos**: requests 50m/64Mi, limits 250m/256Mi.
- **Cadena de acceso**:
  ```
  GQRX (RTL-SDR TCP) → sdr.elarreglador.eu:1234
    → nginx stream DV0 (listen 1234 → 10.8.0.11:1234)
    → LXC proxy device `proxyrtlsdr` en D1 (10.8.0.11:1234 → 127.0.0.1:31234)
    → Service NodePort `rtl-sdr` 31234 → pod rtl-sdr → dongle USB en k8s-worker-1
  ```
- **NetworkPolicy** (`files/sdr/networkpolicy.yaml`): `rtlsdr-allow` — ingress TCP/1234 desde cualquier origen (el tráfico NodePort entra DNAT desde el nodo; el retorno lo cubre conntrack) y egress solo DNS.
- **Despliegue**: `./scripts/deploy-sdr.sh` (etiqueta el nodo, aplica manifests y espera rollout). Los pasos de infraestructura en D1 (device `usb` + proxy LXC) se hacen una sola vez y están en [01-Network.md](./01-Network.md).
- **Instrucciones GQRX del cliente** (los mismos parámetros están publicados en la landing, sección Servicios D-Lab):

  | Parámetro | Valor |
  |-----------|-------|
  | Dispositivo | RTL-SDR TCP |
  | Host | `sdr.elarreglador.eu` |
  | Puerto | `1234` |
  | LNB LO (compensación upconverter Ham It Up +125 MHz) | **−125 MHz** |
  | Sample rate (input rate) | `960000` (`verificado 2026-08-14`; valor publicado en la landing `files/landing/index.html:140`; el defecto de GQRX `2400000` ≈ 38.4 Mbps (`2.4e6 × 16 bit I+Q`) puede saturar el enlace de DV0 — `960000` ≈ 15.4 Mbps, margen seguro) |
  | Clientes simultáneos | 1 |

  Device string alternativo en GQRX: `rtl_tcp=sdr.elarreglador.eu:1234`.
- **Notas operativas**: si el dongle se desenchufa, rtl_tcp muere y el pod se reinicia (se recupera al reenchufar). Si se **re-enumera** (cambia el número de dispositivo USB), LXD no actualiza el nodo en k8s-worker-1 y el pod queda en `CrashLoopBackOff` con `usb_open error -4`: recrear el device `usb` (`lxc config device remove/add`) y reiniciar el pod (ver `incidentes/20261210_sdr-usb-reenumeracion.md`). El pod no tiene PDB: al drenar o apagar k8s-worker-1 queda `Pending` hasta que el nodo vuelva.

## Voz (TTS Kokoro)

- **Acceso público**: solo la web `https://voz.elarreglador.eu` (página de prueba con muestra estática). La API `voz-api.elarreglador.eu` **ya no está publicada** (`verificado 2026-12-14`: `curl -sk -o /dev/null -w '%{http_code}' https://voz-api.elarreglador.eu/health` → `404`; `kubectl -n voz get ingress` → sin recursos): es de uso interno del clúster.
- **Workloads** (`verificado 2026-12-15`): web `voz` en el namespace `projects` (nginx no-root en 8080; artefacto estático en el PVC `nfs-storage-root` → `provisioner-artifacts/voz` por `subPath`, configuración en el ConfigMap `voz-nginx`) y API `voz-api` en el namespace **`cara`** (FastAPI, `kokoro-v1.0.int8.onnx`, WAV 24 kHz; `GET /health`, `GET /v1/voices`, `POST /v1/tts`; límite de 2000 caracteres y 20 peticiones/minuto por IP). El 2026-12-15 se migró desde el namespace `voz` (PVC `voz-api-datos` copiado y verificado, mismo nombre de Deployment/Service): `kubectl -n cara get deploy,svc voz-api` → `voz-api` en `10.99.201.29:80`. `GET /v1/voices` → **54 voces en 9 idiomas** (`verificado 2026-12-14`: es 3, en-us 20, en-gb 8, cmn 8, ja 5, hi 4, pt-br 3, it 2, fr-fr 1).
- **Proxy web → API** (`verificado 2026-12-15`): el `index.html` usa `const API = '/api'` y el ConfigMap `voz-nginx` añade `location /api/ { proxy_pass http://voz-api.cara.svc.cluster.local/; }` (timeouts 300 s, `X-Forwarded-For` **sobrescrito** con `$remote_addr`). La NetworkPolicy `projects-allow` permite egress TCP 8000 al pod `voz-api` (namespace `cara`) y TCP 80 a su ClusterIP `10.99.201.29` (los namespaces `projects` y `cara` no comparten red abierta). Verificado: `https://voz.elarreglador.eu/api/v1/voices` → `200`; `POST /api/v1/tts` (`ef_dora`) → `200` con cabecera `RIFF…WAVE`; `http://voz-api.cara.svc/health` → `200` desde dentro.
- **Ingress web**: `voz` en `projects`, con `force-ssl-redirect` y anotaciones `proxy-read-timeout`/`proxy-send-timeout: 300`, `proxy-body-size: 1m` (la síntesis puede tardar más que el defecto de 60 s).
- **Límite compartido**: la API ve siempre la IP del pod web, así que el cupo de 20 peticiones/minuto es común a todos los visitantes (un texto largo, ≈11 trozos, lo consume casi entero). Alternativa no aplicada: `--proxy-headers` con `--forwarded-allow-ips` restringido en uvicorn.
- **Nota operativa**: el artefacto se editó directamente en el PVC (el pod web lo monta read-only; se usó un pod efímero). Un `POST /api/artifacts/voz` del provisioner con la versión antigua sobrescribiría `index.html` y volvería a apuntar a la URL pública.
- **Namespace `voz` eliminado** (`verificado 2026-12-16`): tras migrar `voz-api` a `cara` y comprobar con `voz` apagado que Cara no falla (`/health` → `200`, `POST /api/say` → `200` con WAV, web de voz → `200`, sin referencias `voz-api.voz` en ConfigMaps ni Deployments), el Señor confirmó su borrado: `kubectl delete namespace voz` → `deleted`, PVC de respaldo y Secret `voz-api-tls` incluidos. Los manifiestos se consolidaron en `/home/opencode/proyectos/cara` (`deploy/voz-api/`).

## Cara (la cara del clúster)

- **Acceso público**: `https://cara.elarreglador.eu` (web con cara paramétrica SVG estilo PAL y subtítulos). Las lecturas (web, expresiones, SSE, trozos de audio) son públicas; las escrituras (`POST /api/say`, CRUD de expresiones) exigen `Authorization: Bearer <token>`.
- **Workloads** (`verificado 2026-12-14`): namespace `cara` con Deployment/Service `cara-api` (FastAPI, `python:3.12-slim-bookworm` por digest, `runAsNonRoot` 10001, `readOnlyRootFilesystem`, requests 250m/256Mi, limits 500m/512Mi), PVC `cara-api-datos` 1Gi (`nfs-storage-v4`, RWO, estrategia `Recreate`) e Ingress `cara.elarreglador.eu` (TLS letsencrypt-http, Secret `cara-tls`, `proxy-buffering off` y read-timeout 3600 para el SSE de `/api/events`).
- **Síntesis de voz**: `cara-api` llama por red interna a `http://voz-api.cara.svc/v1/tts` (Kokoro, mismo namespace `cara`) y cachea los WAV en el PVC (máximo 300 MB con poda). `verificado 2026-12-15`: `POST /api/say` → `200` y `chunks/0` → WAV `RIFF` de 93 868 B.
- **API interna**: cualquier pod del clúster puede hacerle hablar: `POST http://cara-api.cara.svc/api/say` con token; la web recibe la frase por SSE y reproduce los trozos.
- **Token**: Secret `cara-api-token` (clave `CARA_API_TOKEN`) en el namespace `cara`. Una copia accesible solo desde el pod está en `/home/opencode/proyectos/cara/SENSIBLE/cara-api-token` (600) del PVC de OpenCode; nunca en el repo ni en el chat.
- **Nota operativa**: `entrypoint.sh` instala las dependencias en un venv del PVC con intercambio atómico; debe lanzarse `python -m uvicorn` (el script de consola `uvicorn` conserva el shebang del venv temporal `venv.nuevo` y falla tras el intercambio).

### Dictado (web de pruebas + API)

- **Acceso público**: `https://dictado.elarreglador.eu` (web de pruebas; API documentada en `/docs` y `/openapi.json`). Enlace en la landing bajo la card «Cara».
- **Workloads** (`verificado 2026-12-16`): namespace `cara`, Deployment/Service `dictado` `1/1 Running`: contenedor `api` (FastAPI + web, `python:3.12-slim-bookworm` por digest, non-root 10001, FS read-only, venv en el PVC `dictado-datos` 2Gi `nfs-storage-v4`). Ingress con TLS `dictado-tls` (`Ready`); NetworkPolicy: ingress solo desde `ingress-nginx` al 8000, egress DNS + `cara-api:8000`.
- **API**: `POST /api/say` reenvía a `cara-api`; el token vive en el pod (Secret `cara-api-token`) y nunca llega al navegador. Admite tramos `[tag]texto[/tag]` (un `utterance` por tramo, máx. 8). Web pública con rate limit por IP: 10/min y 60/h; 500 caracteres.
- **Venv offline**: el pod no tiene internet (la NetworkPolicy lo bloquea), así que el venv se prepara en el PVC con el Job `dictado-venv-fetch`; `entrypoint.sh` lo adopta comprobando que importa.
- **Modelo pequeño retirado** (`2026-12-16`): se desplegó un sidecar llama.cpp con Qwen3-0.6B para repasar el texto y se retiró el mismo día tras revisión del Señor («la IA sobra»); el GGUF se borró del PVC y `/api/review` ya no existe.
- **Limitación**: Kokoro no interpreta emociones; la emoción va en la expresión de la cara y en la voz solo se aproxima con voz/velocidad/puntuación.
- **Proyecto**: en el workspace del pod de OpenCode, `/home/opencode/proyectos/cara/deploy/dictado/` (junto al resto de Cara).

## MariaDB

- **Acceso**: solo interno al cluster. Sin URL pública ni Ingress: se gestiona por terminal vía `kubectl exec` / `kubectl run` desde el namespace `pods`.
- **Workload**: Deployment `mariadb` (1 réplica, imagen `mariadb:11`, namespace `pods`), Service ClusterIP `mariadb:3306`. Recursos requests 250m/256Mi, limits 1 CPU/1Gi.
- **BD**: `dlab` (usuario `dlab`, password en el Secret `mariadb-secret`, Opaque, gitignored — se genera en despliegue; la password solo viaja en el entorno de `deploy-mariadb.sh`). BD y usuario dedicados para **Node-RED**: `nodered`/`nodered` (password en `info_sensible/nodered-mariadb.env`, gitignored; acceso solo a su propia BD). Args: `--innodb-buffer-pool-size=256M`, `--innodb-flush-log-at-trx-commit=2` (`verificado 2026-09-06` `kubectl -n pods get deploy mariadb -o yaml` → `args: --innodb-buffer-pool-size=256M --innodb-flush-log-at-trx-commit=2`; sin `sync_binlog` explícito, default `1`) — durabilidad reducida: mitiga el `fsync ~66 ms` del Gluster replica HDD sobre NFS-Ganesha (`README-TECH.md:1045`, `incidentes/20260906_jellyfin-lentitud.md:14`), aceptando **riesgo de perder ~1 s de transacciones en corte de energía**; ver `files/mariadb/mariadb.yaml:45`.
- **Almacenamiento**: PVC `mariadb-data` (10Gi, RWO) sobre el **StorageClass `nfs-storage-v4`** (NFSv4, locks integrados sin NLM, ver `README-TECH.md:1045`), montado en `/var/lib/mysql` con `fsGroup: 999`. **Migración vs durabilidad**: el RWO permite que el pod se reprograme de `k8s-worker-1 → k8s-worker-2` conservando el volumen (verificado, `verificado 2026-08-10`; el PV no tiene `nodeAffinity`). Esto garantiza **persistencia del volumen**, no **durabilidad transaccional**: con `innodb_flush_log_at_trx_commit=2` el `redo` se vacía cada segundo, por lo que un corte puede perder el último segundo. RPO real = `1 s` (crash) + `hasta 24 h` (último `mariadb-backup` `0 3 * * *` en ambos masters, ver Backups).
- **NetworkPolicy** (`files/mariadb/networkpolicy.yaml`): `mariadb-allow-pods` — ingress solo TCP/3306 desde pods del namespace `pods`; egress solo DNS (CoreDNS + ClusterIP). **Sin acceso exterior**.
- **Backups** (`files/backup-mariadb.sh`): dump `mariadb-dump --all-databases` vía `kubectl exec` sobre el pod (sin depender de la red del pod) + copia redundante al peer master por SSH. Desplegado en k8s-master-1 y k8s-master-2, cron `0 3 * * *` en `/etc/cron.d/mariadb-backup` → `/backup/mariadb/mariadb-<fecha>.sql`, rotación de 30, log `/var/log/mariadb-backup.log`. La password se lee del Secret en runtime, nunca se versiona. **Solapamiento**: `mariadb-backup 03:00` coincide con `jellyfin-db-backup 03:00 lunes/jueves` (`files/multimedia/jellyfin-backup.yaml`) sobre el mismo brick `192.168.1.30:/vol-storage`; desfasar a `03:30` si se observa contención I/O (`verificado 2026-09-06` sin contención, en vigilancia).
  - **Nota** `(verificado 2026-08-10)`: el cron debe vivir en `/etc/cron.d/mariadb-backup` con el campo de usuario `root`; si se mete en el crontab de usuario (`crontab -e`) el `root` se interpreta como comando y el backup falla cada noche (`/bin/sh: 1: root: not found`). Requiere `/root/.kube/config` en **ambos** masters (kubeconfig `admin.conf`) para que `kubectl` llegue al API Server.
- **Despliegue**: `MARIADB_ROOT_PASSWORD=<clave> MARIADB_PASSWORD=<clave> ./scripts/deploy-mariadb.sh` (las claves solo en el entorno; el Secret se genera por stdin).

## Telegram Bot

Microservicio interno para enviar notificaciones a Telegram desde cualquier pod del cluster. Namespace `pods`.

- **Workload**: Deployment `telegram-bot` (1 réplica, imagen `python:3.12-alpine`, namespace `pods`), Service ClusterIP `telegram-bot:8080`. Sin PVC (stateless), sin Ingress ni LoadBalancer — solo consume el API público de Telegram.
- **Código**: Opción A (imagen pública + ConfigMap): `files/telegram-bot/telegram-bot.yaml` contiene el ConfigMap `telegram-bot-code` con `app.py` (FastAPI) y `requirements.txt` (`fastapi`, `uvicorn`, `httpx` pinnados); el Deployment monta el ConfigMap en `/app` (ro) y un `initContainer` instala deps en `emptyDir /tmp/deps` (`PYTHONPATH=/tmp/deps`). Ver `scripts/deploy-telegram-bot.sh`.
- **API** (acceso abierto intra-cluster, sin auth):
  - `GET /health` → `{"ok":true}` (probes)
  - `POST /notify` → `{"text": str, "parse_mode": "Markdown|HTML"?, "disable_notification": bool?}` → `{"ok":true,"message_id":123}`. Valida `text` no vacío, trunca a 4096 (límite Telegram).
  - `POST /alert` → payload Alertmanager (`{"alerts":[...]}`) → formatea cada alerta `🔥/✅ STATUS alertname [severity] @ instance mountpoint — summary` y reenvía como `text` (`verificado 2026-09-08`: `_format_alert` `files/telegram-bot/telegram-bot.yaml:140` añade `mountpoint/device`, trunca `summary` a 120c, deduplica por `(alertname,instance,mountpoint,device)` y compacta `Grupo: alertname` en vez de dump crudo — evita 10 líneas idénticas de snaps). **Filtro Opción B**: `firing` de `IGNORE_ALERTS` (`Watchdog,TargetDown,etcdMembersDown,etcdInsufficientMembers,KubeCPUOvercommit,KubeMemoryOvercommit,InfoInhibitor,KubeControllerManagerInstanceUnreachable,KubeProxyInstanceUnreachable,KubeSchedulerInstanceUnreachable` — env `IGNORE_ALERTS` `files/telegram-bot/telegram-bot.yaml:33` y `:282`, extendido 2026-11-29) se descarta; `resolved` siempre pasa. Si todo se filtra responde `{"filtered":true}` sin `sendMessage`; filtrado parcial antepone `[filtrado FIRING ignorado: ...]`.
  - Uso desde cualquier pod: `curl -s http://telegram-bot.pods.svc:8080/notify -H 'Content-Type: application/json' -d '{"text":"hola"}'` o `curl -s http://telegram-bot.pods.svc:8080/alert -d @payload.json`
- **Secretos**: `telegram-bot-secret` (Opaque, gitignored — se genera en despliegue; las claves solo viajan en el entorno de `deploy-telegram-bot.sh`): `TELEGRAM_BOT_TOKEN` (de @BotFather) y `TELEGRAM_CHAT_ID` (de `getUpdates`). Nunca se versionan; `info_sensible/telegram.env` (gitignored).
- **Recursos**: requests 50m/64Mi, limits 250m/128Mi; `initContainer` 50m/64Mi → 500m/256Mi. `readOnlyRootFilesystem`, `runAsNonRoot` (1000), `drop ALL`, `seccomp RuntimeDefault`.
- **NetworkPolicy** (`files/telegram-bot/networkpolicy.yaml`): `telegram-bot-allow` — ingress TCP/8080 desde **cualquier namespace** (`namespaceSelector: {}`) + puerto abierto para probes; egress solo DNS (CoreDNS 53) + `0.0.0.0/0:443` (Telegram Bot API). Para hardening futuro restringir a `149.154.160.0/20` + `91.108.4.0/22`.
- **Probes**: `startup`/`readiness`/`liveness` con `httpGet /health` (`timeoutSeconds: 5`).
- **Despliegue**: `TELEGRAM_BOT_TOKEN=<token> TELEGRAM_CHAT_ID=<id> ./scripts/deploy-telegram-bot.sh` (las claves solo en el entorno; el Secret se genera por stdin, idempotente). Requiere `KUBECTL_HOST` (por defecto `server`). Para solo actualizar código/filtro sin rotar secretos: `cat files/telegram-bot/telegram-bot.yaml | ssh server "kubectl apply -f -" && ssh server "kubectl -n pods rollout restart deploy/telegram-bot"`.
- **Alertmanager routing**: fuente de verdad `files/monitoring/alertmanager-config.yaml` (Opción B) con `repeat_interval 12h` y rutas para `HostDown|ClusterNodeNotReady|DiskPressureHost|CertificateExpiring|AdguardDown` + `critical|warning` no ruido (excluye también los tres `Kube*InstanceUnreachable` desde 2026-11-29) + `PodRestarted` (receptor `telegram-pod-restart`, `send_resolved: false`, ver arriba). Se aplica con `scripts/patch-alertmanager.sh` (patch Secret + restart). Ver `scripts/patch-alertmanager.sh:12`.
- **Regla `KubeJobFailed` parcheada** (`verificado 2026-11-29`): el `expr` del PrometheusRule `kube-prometheus-stack-kubernetes-apps` (`groups[0].rules[13]`) se acota a Jobs iniciados en la última hora con `and on(namespace, job, job_name) (time() - kube_job_status_start_time < 3600)`. Fuente `files/monitoring/kubejobfailed-rule.yaml`, aplicada con `scripts/patch-kubejobfailed.sh`; un `helm upgrade` la restaura. Motivo: los Jobs fallidos se conservan (`failedJobsHistoryLimit`) y `kube_job_failed > 0` sin ventana mantenía en FIRING incidencias antiguas.
- **Integración**: Alertmanager `webhook_configs: url: http://telegram-bot.pods.svc:8080/alert` (`send_resolved: true`; la ruta de reinicios usa un receptor aparte con `send_resolved: false`), Node-RED `http request`, CronJobs con `curl`.

## OpenCode remoto (sandbox de proyectos)

Instalación **nueva e independiente del repo D-Lab**: un agente de programación accesible por web para crear proyectos nuevos. Tiene `kubectl` con la ServiceAccount `opencode-agent`, acotado por RBAC: escritura solo en `cara`, `provisioner` y `projects`, lectura global sin Secrets, y sin acceso a los hosts.

- **Workload**: namespace `opencode`, Deployment `opencode` (1 réplica `Recreate`, nodeSelector `eu.elarreglador/worker=true`) con initContainers (`git-install`, `install-programming-tools`) y dos contenedores en el mismo pod:
  - `opencode`: imagen `ghcr.io/anomalyco/opencode:2.4.2` (entrypoint `opencode`), `serve --hostname 0.0.0.0 --port 4096`, `HOME=/home/opencode`. Contraseña web desde el Secret `opencode-auth` (`OPENCODE_PASSWORD`), inyectado por stdin desde `info_sensible/opencode.env` (600, gitignored).
  - `playwright-mcp`: imagen `mcr.microsoft.com/playwright/mcp:v0.0.86` (entrypoint `tini → node /app/cli.js --headless --browser chromium --no-sandbox`), args `--host 0.0.0.0 --port 8931`. OpenCode lo configura como MCP remoto `http://127.0.0.1:8931/mcp` con `oauth: false` en `files/opencode/configmap.yaml`.
- **Recursos** `(verificado 2026-11-29)`: `opencode` requests 500m/512Mi, limits **2 CPU/3Gi** (antes 200m/256Mi → 1 CPU/1Gi); `playwright-mcp` sin cambios (300m/512Mi → 1500m/2Gi). Motivo: `flutter build web` (dart2js) con el SDK en `/home/opencode/SDK/flutter/bin/flutter` (PVC) agotaba el techo de 1 GiB → **11 `OOMKilled`/exit 137 en 19 h**, el último `2026-11-29T10:16:05Z` tras ~7 min de build (`kubectl -n opencode describe pod -l app=opencode`). Tras `kubectl apply -f deployment.yaml` + `rollout status`: pod `opencode-64d475bbd5-46c96` `2/2 Running`, `Restart Count: 0`, `cpu: 2`/`memory: 3Gi`, `curl -s -o /dev/null -w '%{http_code}' -u opencode:<pwd> https://opencode.elarreglador.eu/api/info` → `200`, `/api/mcp` → `playwright` y `provisioner` `connected`. **Pendiente de confirmar con un build real de Flutter** que 3Gi bastan. **Aviso**: los límites sumados de `k8s-worker-2` pasan de 110% a **139%** de memoria (7987Mi → 10035Mi) y de 175% a 200% de CPU (`kubectl describe node k8s-worker-2 | sed -n '/Allocated resources/,/hugepages/p'`): el sobrecompromiso ya existía y se acepta para no cortar el build, pero si aparece presión de memoria en el nodo, compilar en el host y entregar solo `build/web`. `kubectl top` no inspectable aquí (*Metrics API not available*): vigilar con `describe` y eventos.
- **Configuración inmutable**: ConfigMap `opencode-config` montado **solo en lectura** en `/home/opencode/.config/opencode/` (`opencode.jsonc` + `AGENTS.md`), de modo que el agente no pueda rebajarse sus propias reglas. `policies` deniegan `shell:ssh|lxc|sudo|systemctl|docker|mount *` (se retiró la de `kubectl`, ahora capacidad acotada por RBAC); `permissions` deniegan leer `*.env`. **Ya no hay regla que deniegue `git push`**: se retiró a petición del Señor; `AGENTS.md` recuerda que no se debe hacer push sin petición explícita. No hay credenciales Git ni acceso a `info_sensible/`.
- **`AGENTS.md` del pod** `(verificado 2026-12-14)`: configuración global del Señor fusionada con las restricciones del sandbox — trato de «usted»/«Señor», formación al usuario (píldora teórica, glosario), SOLID/DRY/KISS/Clean Code, `TODO.md` + `.worktrees`, prefijo `eu.elarreglador`, secretos fuera del código y línea de identidad («OpenCode remoto del pod D-Lab»; el agente local atiende la cola). Se omite a propósito el bloque context7 del `AGENTS.md` local porque el MCP context7 no está configurado en este pod (solo `playwright` y `provisioner`). Verificado: YAML válido, `kubectl apply --dry-run=server` OK, rollout a `opencode-6fc98ffff7-ddhll` `2/2 Running` con 0 reinicios, y `sha256` del fichero montado idéntico al del ConfigMap (`a055e89e…`). Prueba conversacional pendiente: `Free usage limit reached` del proveedor free.
- **Persistencia**: PVC `opencode-data` 10Gi RWO `nfs-storage-v4` montado en `/home/opencode` (workspace, sesiones y credenciales de OpenCode Console). El contenedor `opencode` lleva **`workingDir: /home/opencode`** para que el *location* por defecto del servidor sea el PVC: sin esto era `/` (decía `/api/mcp`) y los proyectos no sobrevivían al pod. Perfil del navegador y `/tmp` en `emptyDir` (efímeros).
- **Base de datos de sesiones** `(verificado 2026-12-14)`: SQLite en `/home/opencode/.local/share/opencode/opencode.db` (más `-wal` y `-shm`) sobre el PVC `opencode-data`; ahí viven las conversaciones del pod y sobreviven a los reinicios. Para consultarla: copiar los **tres** ficheros a un directorio temporal (copiar solo el `.db` da `database disk image is malformed`) y abrir la copia con `sqlite3`; tablas clave `session_v2` (título, directorio, fechas) y `session_message` (mensajes y partes en JSON). `opencode session list` solo enumera las sesiones del proyecto del directorio actual, por eso puede salir vacío aunque existan conversaciones.
- **Aislamiento** (`files/opencode/networkpolicy.yaml`): `automountServiceAccountToken: false` (el token de la SA se monta a mano, solo en `opencode`, ver abajo); ingress TCP/4096 solo desde `ingress-nginx`; egress DNS a CoreDNS + API Server (`10.96.0.1:443` y `192.168.1.21/.22:6443`) + servidor adb del teléfono (`192.168.1.32:5037`) + HTTP/HTTPS a `0.0.0.0/0` **excepto** `10.96.0.0/12` (resto de Services), `10.244.0.0/16` (pods), `192.168.1.0/24` (LAN) y `10.8.0.0/24` (WireGuard). Contenedores `runAsNonRoot`, `readOnlyRootFilesystem`, `drop ALL`, `seccomp RuntimeDefault`.
- **kubectl y RBAC** `(verificado 2026-12-16)`: `files/opencode/rbac.yaml` crea la SA `opencode-agent` en `opencode`, `RoleBinding` a `admin` en `cara`, `provisioner` y `projects`, y `ClusterRoleBinding` a `view` (lectura global, sin Secrets). El token es un volumen proyectado de 1 h renovado por kubelet montado **solo** en el contenedor `opencode` (`playwright-mcp` no lo recibe); `kubectl` v1.36.2 (alineado con el cluster) se descarga de `dl.k8s.io` verificando el `sha256` publicado en `install-programming-tools`. Verificado en el pod `opencode-5f56bcc7fc-lwvhn` `2/2 Running` 0 reinicios: `kubectl version --client` → v1.36.2; `kubectl get --raw=/readyz` → `ok`; `auth can-i create pods` → `yes` en los tres namespaces y `no` en `pods`/`multimedia`/`opencode`; `create namespaces` → `no`; `get secrets -n multimedia` → `no`; `delete pvc -n projects` → `yes`; smoke test `kubectl -n projects run opencode-smoke --image=busybox:1.36` → `1/1 Running` y borrado; lectura de pods en `multimedia` OK; `/api/info` → `200`. `ls /var/run/secrets/kubernetes.io/serviceaccount` en `playwright-mcp` → inexistente.
- **Skill vaultwarden** `(verificado 2026-12-19)`: `files/opencode/skills/vaultwarden/` (`SKILL.md` + `scripts/vaultwarden-agent.sh`) → ConfigMap `vaultwarden-skill` generado por `deploy-opencode.sh` y montado read-only en `/home/opencode/.config/opencode/skills/vaultwarden/`. La cuenta limitada del agente recibe `VAULTWARDEN_AGENT_EMAIL/PASSWORD` y `VAULTWARDEN_SERVER_URL` por `envFrom` del Secret `vaultwarden-agent` (desde `info_sensible/vaultwarden-agent.env`, 600, gitignored). El `AGENTS.md` del pod obliga a guardar las credenciales de automatización en Vaultwarden (org `d-lab`, colección `automatizacion`), nunca en el repo, el workspace ni el chat. El cliente `bw` está en preparación en el PVC (`@bitwarden/cli-dlab`) con lanzador `.toolchain/bin/bw`; verificación operativa pendiente.
- **Exposición**: Service `opencode-web` ClusterIP 4096, Ingress `https://opencode.elarreglador.eu` con `force-ssl-redirect` y `Certificate letsencrypt-http`. Requiere registro DNS externo previo. La sesión web dura 30 días; cambiar la contraseña cierra todas las sesiones.
- **Despliegue**: `./scripts/deploy-opencode.sh` (idempotente, `dry-run=server` por fichero, Secret por stdin, `KUBECTL_HOST` por defecto `server`). Requiere `info_sensible/opencode.env` y `info_sensible/nodered-agent.env` (`NODERED_OPENCODE_PASSWORD`); si falta el segundo, para un cambio solo de `configmap.yaml` basta aplicar el ConfigMap y parchear la anotación `opencode.config.sha256` del Deployment para forzar el rollout. Opcionalmente, para usar OpenCode Console: `/connect` en la web UI con `elarreglador_d-lab@protonmail.com`; la credencial queda en el PVC y sobrevive a un `rollout restart`. **Modo free sin cuenta**: no hace falta `/connect`; los modelos `-free` están disponibles y `GET /api/credential` está vacío. El flujo de emparejamiento (código de 5 min, cookie de 30 días) y la app Android oficial están en `AGENTS.md`.
- **Landing** `(verificado 2026-11-28)`: tarjeta «OpenCode» en la sección «Servicios D-Lab» de `elarreglador.eu` (icono `dev.svg`, enlace a `opencode.elarreglador.eu`, nota de contraseña y emparejamiento), publicada con `./scripts/deploy-landing.sh`. `curl -s -o /dev/null -w '%{http_code}' https://elarreglador.eu` → `200`; `curl -s https://elarreglador.eu | grep -o 'opencode.elarreglador.eu'` → `opencode.elarreglador.eu`; `kubectl -n default get pods -l app=landing` → 2/2 Running.
- **Verificación** `(verificado 2026-11-28)`: `./scripts/deploy-opencode.sh` → pod `opencode-598d86cbf-bv9bl` `2/2 Running` en `k8s-worker-2`, PVC `Bound`, `kubectl -n opencode get certificate opencode-elarreglador-eu` → `Ready=True`; `curl -s -o /dev/null -w '%{http_code}' -u opencode:<pwd> https://opencode.elarreglador.eu/api/info` → `200`; `kubectl -n opencode exec deploy/opencode -c opencode -- opencode --server http://127.0.0.1:4096 api get /api/mcp` → `{"name":"playwright","status":{"status":"connected"}}`; `kubectl -n opencode exec deploy/opencode -c playwright-mcp -- node -e "…net.connect…"` → `1.1.1.1:443 ABIERTO`, `10.96.0.1:443`/`10.8.0.1:9622`/`192.168.1.11:22` `BLOQUEADO (timeout)`; `kubectl -n opencode exec deploy/opencode -c opencode -- ls /var/run/secrets/kubernetes.io/serviceaccount` → `SIN_TOKEN_SA` (histórico: superado el 2026-12-16 por el token acotado de `opencode-agent`).
- **Gotcha**: ejecutar `opencode mcp list` **dentro** del pod sin `--server` intenta arrancar un segundo servicio y falla con `EACCES` en `/home/opencode/.config/opencode/service.json` (el dir lo creó kubelet con uid `nobody` y modo `755`). Usar siempre `opencode --server http://127.0.0.1:4096 mcp list`. El servidor en marcha sí lee la config (confirmado en `GET /api/config`).
- **Cuota free agotada** `(verificado 2026-12-14)`: el proveedor `opencode` usa `apiKey: "public"`, así que la cuota de los modelos free es compartida y puede agotarse sin cuenta conectada. Síntoma: `opencode run` termina con `Free usage limit reached`; el gateway de inferencia responde **HTTP 429** con `retry-after` (≈3751 s ≈ 1 h en la prueba). Cambiar `--model` solo ayuda si otro modelo free tiene capacidad en ese momento; la sesión **sí se crea** (`outcome: failed`) y se reintenta con el mismo `--session`.
- **Persistencia del workspace** `(verificado 2026-11-28)`: `kubectl -n opencode exec deploy/opencode -c opencode -- pwd` → `/home/opencode`, `opencode --server http://127.0.0.1:4096 api get /api/mcp` → `"location":{"directory":"/home/opencode"}`; se escribió `/home/opencode/.persistence-check` antes del rollout y seguía intacto después (marker `marker-1795873539`), con `API /api/info` → `200` y MCP `connected` tras la recreación del pod.
- **Git disponible** `(verificado 2026-11-29)`: la imagen `ghcr.io/anomalyco/opencode:2.4.2` es Alpine mínimo sin git y el contenedor principal lleva `readOnlyRootFilesystem: true`, así que no se puede `apk add` en caliente. El initContainer `git-install` (imagen pinnada `alpine/git:v2.52.0`, `runAsUser 10001`, `readOnlyRootFilesystem`, `drop ALL`, seccomp RuntimeDefault) copia `/usr` a un `emptyDir` `/opt/gitroot`. Un wrapper `/opt/gitroot/bin/git` exporta `LD_LIBRARY_PATH=/opt/gitroot/usr/lib:/opt/gitroot/lib`, `GIT_EXEC_PATH=/opt/gitroot/usr/libexec/git-core` y `GIT_TEMPLATE_DIR=…` antes de ejecutar el binario real: sin `LD_LIBRARY_PATH`, `git-remote-https` falla con `Error relocating … curl_multi_strerror: symbol not found` porque carga el `libcurl` de la imagen base. `PATH` antepone `/opt/gitroot/bin` al PATH original. Verificado: initContainer `Completed`, pod `2/2 Running` y 0 reinicios, `command -v git` → `/opt/gitroot/bin/git`, `git --version` → `2.52.0`, `git ls-remote https://github.com/git/git.git HEAD` → `acba8bf…`, `git init -q /tmp/gitcheck` + `git status --short` OK, `grep -i git opencode.jsonc` → sin regla (push permitido), `curl -u opencode:<pwd> https://opencode.elarreglador.eu/api/info` → `200`. **Gotcha**: `cp -a` desde la imagen de origen falla como no-root (`can't preserve ownership`); usar `cp -r`. Se descartó la alternativa de `apk --root` por requerir root en el initContainer y la de imagen derivada por añadir un build/import manual.

- **Teléfono Android por adb (USB en D2, 2026-12-18)**: el teléfono (Xiaomi, USB `2717:ff48` MTP+ADB) se pasa al LXC `k8s-worker-2` (`lxc config device add k8s-worker-2 phone usb vendorid=2717`) y un `adb-server.service` dentro del LXC escucha en `192.168.1.32:5037` (cortafuegos: solo localhost, pod CIDR `10.244.0.0/16` y nodos `.31/.32`). El pod recibe `ADB_SERVER_SOCKET=tcp:192.168.1.32:5037` como variable del Deployment y usa el cliente `adb` de platform-tools, enlazado en `.local/tools/bin/adb` por el initContainer (`verificado 2026-12-20`; la instalación manual anterior se perdió al reconstruirse el prefijo); G9 exporta la misma variable en `~/.bashrc` y el cortafuegos del LXC también admite su IP (`192.168.1.102`, y `10.8.0.100` por WireGuard). El pod puede correr en cualquier worker: solo habla TCP con el servidor. **Hallazgo**: los LXC usan red macvlan sobre `enp2s0`, y macvlan no puede comunicarse con la IP del propio host que la aloja (`nc` desde el LXC a `192.168.1.12:5037` → timeout, sin llegar al cortafuegos) — por eso el servidor adb no vive en D2 sino en el LXC. Reproducible con `./scripts/setup-adb-server.sh`. La clave del servidor vive en `/root/.android/adbkey` del LXC (`Environment=HOME=/root` en la unidad), estable entre reinicios, para que el «Siempre permitir» del teléfono no vuelva a preguntar. **Verificado 2026-12-18 desde el pod**: `adb devices` → `device` (Redmi 7A, `pine_eea`, Android 10/MIUI 12, SDK 29); `adb shell id` → `uid=2000(shell)`, sin `su` (sin root); `pm list packages` → 305; `dumpsys battery` OK; `content query --uri content://sms` se ejecuta sin error de permisos pero el teléfono no tiene SMS (0 filas). **Caveats MIUI**: instalar apps puede requerir «Instalar via USB» (a veces pide cuenta Mi) y `input`/concesión de permisos, «Depuración USB (Ajustes de seguridad)». **Recuperación permanente**: `phone-usb-sync.timer` en D2 (cada 20 s) compara el nodo USB actual del host con el del LXC y, si LXD no lo refrescó tras un reenchufado, reengancha el dispositivo y reinicia `adb-server` (verificado: eliminado el dispositivo del LXC → reenganchado solo en <45 s, `adb devices` → `device`). **Consolidado 2026-12-18**: IP estática `192.168.1.15/24` en el teléfono (gw `.1`, DNS `.61`/`8.8.4.4`; por red guardada), debloat agresivo reversible (`files/phone/debloat.tsv`, `scripts/phone-debloat.sh`): 305 → 241 paquetes (64 desinstalados y `com.miui.android.fashiongallery` deshabilitado por `Failure [-1000]`); Termux 0.118.3 instalado desde el APK de GitHub y accesible por `run-as`; **`adb install` sigue bloqueado por MIUI** (`INSTALL_FAILED_USER_RESTRICTED`) incluso con «Instalar vía USB» activo, y la vía que funciona es la UI del gestor de archivos autorizando «instalar apps desconocidas»; `kubectl` se enlaza en `.toolchain/bin` porque OpenCode antepone su toolchain al PATH. Detalle en `specs/05-telefono-android.md`.

- **Skill android-phone** `(verificado 2026-12-20)`: `files/opencode/skills/android-phone/SKILL.md` → ConfigMap `android-phone-skill` generado por `deploy-opencode.sh` y montado read-only en `/home/opencode/.config/opencode/skills/android-phone/`. Recetas adb (pantalla, entrada, volcado de UI, logs, ficheros, Termux, `adb reverse`), reglas de seguridad (sin root, no volcar SMS/notificaciones al chat, confirmación antes de reiniciar/desinstalar/borrar) y recuperación. El cliente `adb` es el de platform-tools enlazado por el initContainer en `.local/tools/bin/adb`: sin ese enlace `adb: not found` aunque la red al servidor del LXC funcione (`nc -z 192.168.1.32 5037` → OK).

## API de aprovisionamiento de proyectos (provisioner)

Servicio intermedio que permite a OpenCode crear proyectos con plantillas validadas (la vía controlada frente a su `kubectl` acotado). Namespace `provisioner` (API) + `projects` (workloads).

- **API**: `files/provisioner/configmap.yaml` contiene `api.py` (solo stdlib de Python, sin `pip` en arranque): servidor MCP JSON-RPC sobre Streamable HTTP en `/mcp` + REST `/healthz`, `/api/projects` y `POST /api/artifacts/<nombre>?template=<plantilla>` (subida del sitio, Bearer, gzip, ≤128 MiB por chunks a `/tmp`). Imagen `python:3.12-alpine`, 1 réplica en workers, `runAsNonRoot`/`readOnlyRootFilesystem`/`drop ALL`, SA `provisioner-api`.
- **Permisos**: `Role` limitado al namespace `projects` para deployments, services, configmaps, pods, `pods/log`, events e ingresses. Sin `secrets`, sin RBAC, sin nodes, sin otros namespaces. Token `PROVISION_API_TOKEN` desde `info_sensible/provisioner.env` (600, gitignored), inyectado por stdin en los Secrets `provisioner-auth` de `provisioner` y `opencode`.
- **Red y almacenamiento**: Service ClusterIP fijo `10.108.0.50:8080`. OpenCode alcanza el **pod** del API (seleccionado por namespace+etiqueta en su NetworkPolicy) y, desde 2026-12-16, también el API Server para `kubectl`; el resto de Services sigue bloqueado. El API solo egresa a DNS y a los endpoints reales del API Server (`192.168.1.21/.22:6443`). Los artefactos grandes viven en `/vol-storage/provisioner-artifacts` (exportación NFSv4 `192.168.1.30`, GlusterFS vía NFS-Ganesha) y se montan read-only en los pods web con `subPath`; `files/provisioner/nfs-volumes.yaml` declara **dos PV/PVC estáticos sobre la misma exportación** (uno en `provisioner`, otro en `projects`) porque un PVC no cruza namespaces. `files/provisioner/init-artifact-dir.yaml` crea el directorio con `10001:10001` mediante un Job efímero con `runAsUser: 0`.
- **Herramientas MCP**: `project_create`, `project_list`, `project_status`, `project_logs`, `project_delete`. En las plantillas web, `artifact_ref` (nombre del artefacto ya subido) monta el sitio por NFS sin ConfigMap ni initContainer; `files_base64` sigue disponible para sitios pequeños y se descomprime en un `emptyDir`. Solo plantillas `static-web`, `flutter-web` (nginx con fallback SPA), `python-api`, `node-api`; imágenes pinnadas, sin YAML arbitrario, sin `privileged`/`hostPath`/`hostNetwork`, sin token de SA en los pods creados. Nombres DNS-1123 con lista de reservados; recursos etiquetados `owner=opencode` y `project=<nombre>`; `project_delete` borra también el artefacto.
- **Límites por plantilla**: petición MCP 2 MiB; `source` de python/node 1 MiB; `files_base64` 700 KiB sin comprimir / 256 KiB por fichero / 200 ficheros (techo de etcd); subida REST 128 MiB gzip / 1 GiB sin comprimir / 5000 ficheros / 32 MiB por fichero / 10 por minuto. Validación estricta: `index.html` en la raíz y, para `flutter-web`, `main.dart.js`; sin symlinks, rutas absolutas ni `..`. Ya no se sirve la página de marcador de posición: sin artefacto válido, `project_create` devuelve `400` y no crea recursos.
- **Exposición**: cada proyecto se publica en `https://<nombre>.elarreglador.eu` (Ingress + cert-manager ingress-shim). Namespace `projects` con cuota 4 CPU/8 Gi/20 pods, LimitRange y NetworkPolicy (solver ACME 8089 permitido).
- **Instrucciones del agente**: `PROJECTS.md` se monta read-only desde el ConfigMap de OpenCode en `/etc/opencode-instructions/PROJECTS.md` y se carga vía `instructions` en `opencode.jsonc`. Contiene rangos IP, hosts, StorageClasses, lo que no debe tocar, los límites y el comando de subida con `nc`.
- **Verificación** `(verificado 2026-11-29)`: `./scripts/deploy-provisioner.sh` → PV/PVC `Bound`, Job `init-artifact-dir` completado, pod `1/1 Running`, `/healthz` → `{"ok":true}`. Desde el pod de OpenCode, subida por `nc` de un `static-web` → `{"files":2,"bytes":44}`; `project_create` con `artifact_ref` → `ready:1`, `ls /usr/share/nginx/html` con `index.html` y `assets/style.css`, `curl https://dlab-test-provisioner.elarreglador.eu/` → `200` con el HTML y `/assets/style.css` → `200`. Segunda subida distinta al mismo nombre → la URL sirve el contenido nuevo sin recrear el pod (idempotente). `flutter-web` con `index.html` + `main.dart.js` → `ready:1` y `curl` → `200` con el HTML SPA; su ConfigMap nginx no contiene `@empty`. Rechazos confirmados: sin `index.html` → `400`, `flutter-web` sin `main.dart.js` → `400`, cuerpo >128 MiB → `413`, `project_create` sin artefacto → `400`, `artifact_ref` + `files_base64` juntos → `400`. `project_delete` borró ingress/service/deployment/configmap y el directorio del artefacto. La verificación anterior `(2026-11-28)` sigue siendo válida para `files_base64`.
- **Gotchas**: (1) kube-proxy hace DNAT antes de la NetworkPolicy: permitir `10.108.0.50/32` no basta; hay que seleccionar el **pod destino** por `namespaceSelector`+`podSelector` (y en el API, los endpoints `192.168.1.21/.22:6443`, no el ClusterIP). (2) cert-manager HTTP-01 necesita egress/ingress al puerto **8089** del solver en `projects`, o el certificado nunca se emite. (3) nginx no-root no puede usar el puerto 80 ni escribir `/var/cache/nginx`: las plantillas web escuchan en 8080 y montan `emptyDir` en `/var/cache/nginx` y `/var/run`. (4) Un volumen `nfs:` directo de pod usa NFSv3 y falla (`mount system call failed`): hay que usar PV con `mountOptions: nfsvers=4.0,minorversion=0`. (5) BusyBox `wget --post-file` trunca binarios porque calcula `Content-Length` con `strlen` (un gzip tiene un NUL en el byte 3): subir con `nc` y `Content-Length` de `wc -c`. (6) `api.py` y `PROJECTS.md` se montan con `subPath`, así que kubelet no los refresca: los scripts de despliegue parchean una anotación con el `sha256` del ConfigMap para forzar el rollout solo cuando cambia el contenido.

## Vaultwarden (gestor de claves)

Servidor compatible con Bitwarden para claves personales y para una cuenta limitada del agente. Namespace `vaultwarden`; detalle en `specs/06-vaultwarden.md`.

- **Workload**: Deployment `vaultwarden` (1 réplica, imagen `vaultwarden/server:1.37.5`, `ROCKET_PORT=8080`, `SIGNUPS_ALLOWED=false`, `WEBSOCKET_ENABLED=false`), Service ClusterIP `vaultwarden:80` y Ingress `https://vault.elarreglador.eu` + Certificate `letsencrypt-http`.
- **Seguridad**: contenedor no-root `10001`, `readOnlyRootFilesystem` con `emptyDir` en `/tmp`, `drop ALL` y seccomp `RuntimeDefault`; NetworkPolicy `vaultwarden-allow` (ingress solo desde `ingress-nginx`, egress DNS + SMTP 587/465). `ADMIN_TOKEN` en el Secret `vaultwarden-auth` desde `info_sensible/vaultwarden.env` (600, gitignored); nunca se imprime. SMTP de Gmail en el Secret `vaultwarden-smtp` (`verificado 2026-12-18`: correo de prueba aceptado).
- **Almacenamiento**: PVC `vaultwarden-data` 5Gi y PVC `vaultwarden-backup` 5Gi, ambos `nfs-storage-v4`. CronJob `vaultwarden-backup` (`30 3 * * *`, retención 7) con copia consistente de SQLite y `data-files.tgz` (excluye `-wal`/`-shm`). Verificado `2026-12-18`: `pragma integrity_check` → `ok`.
- **Despliegue**: `./scripts/deploy-vaultwarden.sh` (idempotente, `dry-run=server`, Secret por stdin).
- **Estado (2026-12-19)**: cuenta personal `dlab.cluster@gmail.com`, organización `d-lab` y 2 colecciones; SMTP de Gmail configurado en `vaultwarden-smtp` (correo de prueba aceptado); cuenta limitada del agente `dlab.cluster+agente@gmail.com` confirmada por el propietario, con acceso de escritura a 1 colección. 2FA descartado por decisión del Señor. Skill `vaultwarden` montada en el pod de OpenCode (ver arriba). Pendiente: verificar el cliente `bw` y registrar el cliente en G9.

## IA local y Cluster AI (retiradas 2026-11-16)

La IA local (Ollama + `qwen2.5-coder:3b`) y el chat de Telegram con IA local (`@Dlab_assistant_bot`, RAG + monitor) se **retiraron** del cluster. Se eliminó el namespace `ia` completo, incluidos los Deployments `ollama` y `cluster-ai-api`, el CronJob `docs-sync`, los PVCs `ollama-models` (20Gi) y `docs-cache` (1Gi), y el device LXC `proxyollama` (WireGuard `10.8.0.11:31434`). Motivo: liberar CPU/RAM/almacenamiento para otras tareas. Referencias históricas en `Benchmark-LLM.md` (marcado como histórico) y en el historial de git.

Recursos liberados: quota del namespace `ia` (requests 4 CPU/8Gi, limits 8 CPU/16Gi) y 21Gi de PVC. No se reasignaron a un workload concreto.

## Cluster AI (retirado 2026-11-16)

Retirado junto con Ollama (ver sección anterior). Namespace `ia` eliminado del cluster; manifiestos y scripts asociados (`files/cluster-ai/`, `scripts/deploy-cluster-ai.sh`, `scripts/simulate-cluster-ai.sh`) eliminados del repositorio. Secret `info_sensible/cluster-ai.env` eliminado.

## PDBs y NetworkPolicies

- **PDBs** (manifiestos en `files/pdbs/`): `landing`, `coredns`, `ingress-nginx`, `calico-kube-controllers`, `calico-typha`, `grafana`, `prometheus`, `alertmanager`.
- **NetworkPolicies** (manifiestos en `files/networkpolicies/`, `files/mariadb/networkpolicy.yaml`, `files/nodered/networkpolicy.yaml`, `files/sdr/networkpolicy.yaml`, `files/telegram-bot/networkpolicy.yaml`, `files/multimedia/networkpolicy-*.yaml`, `files/adguard/networkpolicy.yaml`, `files/opencode/networkpolicy.yaml`, `files/vaultwarden/networkpolicy.yaml`): `landing-allow-ingress-nginx` (default, app=landing), `coredns-allow-dns` (kube-system), `mariadb-allow-pods`, `nodered-allow-ingress-nginx`, `rtlsdr-allow`, `telegram-bot-allow` (pods → telegram-bot:8080 abierto + egress 443 Telegram), `media-public` (Jellyfin/qBittorrent/aMule, `ipBlock: 192.168.1.0/24`), `qbittorrent-allow-torrent` (6881), `amule-allow-p2p` (4662/4672/4665), `multimedia-egress` (DNS + `0.0.0.0/0`), `adguard` (53 LAN + 3000 ingress-nginx + egress upstream/listas) y `vaultwarden-allow` (ingress-nginx → 8080 + egress DNS). El resto del tráfico se rige por Calico policy-only. Las de acceso LAN se ampliaron para permitir `192.168.1.0/24` y solo funcionan si el Service LoadBalancer usa `externalTrafficPolicy: Local`. `ollama-allow` retirado con la IA (2026-11-16).

## Notas operativas

- **Alertas firing por diseño**: `TargetDown`, `etcdMembersDown`, `etcdInsufficientMembers` (targets `kube-etcd`/`kube-scheduler`/`kube-controller-manager`/`kube-proxy` no exponen métricas en los puertos por defecto en LXC) y `Watchdog` (centinela). La cadena principal (kubelet, apiserver, coredns, node-exporter, hosts) está **up**.
- **Credenciales**: nunca en el repo. Grafana → usuario `elarreglador` (garantizado por `scripts/grafana-user.sh`; passwords en `info_sensible/grafana-user.env`, gitignored) y `admin` (Secret `kube-prometheus-stack-grafana`). Clave web / secretos → `info_sensible/` (gitignored).
- **sudo en DV0/D1/D2** (`verificado 2026-08-18`): el usuario `elarreglador` tiene `NOPASSWD: ALL` vía `/etc/sudoers.d/elarreglador-nopasswd` (antes solo `poweroff`/`systemctl`/`true` sin password). Se amplió para poder instalar/administrar agentes de monitoreo y gestionar unidades systemd remotas por SSH sin TTY. La password de sudo (no va al repo) sigue siendo la que define el señor en cada máquina.
- **CNI Calico — tokens de `calico-kubeconfig`** (`verificado 2026-09-06` con `ssh D1 "lxc exec k8s-master-1 -- cat /etc/cni/net.d/calico-kubeconfig"` y `kubectl -n kube-system get secret calico-cni-plugin-token -o yaml`): el token original del SA `calico-cni-plugin` usado por el plugin CNI en los 4 nodos (`/etc/cni/net.d/calico-kubeconfig`) **expiró** (BoundServiceAccountToken con `expirationSeconds` — el emitido por kubeadm el 2026-08-01 caducó a las 24 h y todos los pods nuevos fallaban con `error getting ClusterInformation: ... Unauthorized`). Mitigación aplicada: Secret legacy `calico-cni-plugin-token` (`type: kubernetes.io/service-account-token`, anotación `kubernetes.io/service-account.name: calico-cni-plugin`) que genera un JWT **sin `exp`/`iat`** (verificado `2026-09-06`: payload sin `exp`, `iss: kubernetes/serviceaccount`, `sub: system:serviceaccount:kube-system:calico-cni-plugin`) — larga duración sin expiración automática. Se reescribió el campo `token:` de ese kubeconfig en los 4 nodos (`/etc/cni/net.d/calico-kubeconfig` en `k8s-master-1/2`, `k8s-worker-1/2` verificado 2026-09-06) y el rollout de Radarr completó; segunda rotación el 2026-08-29 por reinstalación del CNI. **Tercera rotación el 2026-10-01**: el token caducó otra vez, esta vez solo en `k8s-worker-1` y `k8s-master-1` (`sha256` del kubeconfig `a5197bd6…` en los 4 nodos tras corregir; `3de67e10…` el caducado en worker-1). Sintoma: los pods nuevos en esos nodos se quedaban en `ContainerCreating` con `FailedCreatePodSandBox … calico … error getting ClusterInformation: connection is unauthorized: Unauthorized`. **Cuarta rotación el 2026-12-24**: los cuatro kubeconfig tenían tres hashes distintos y ninguno coincidía con el Secret; `jellyfin-auto-scan` quedó en `ContainerCreating` en `k8s-worker-2`. Rotados los 4 con `calico-kubeconfig.bak-20261224` y `sha256 d5d30b3c…` igual al Secret; el Job completó `HTTP 204` sin reiniciar `calico-node` (detalle en `incidentes/20261224_cronjobs-multimedia-suspendidos.md`). Procedimiento aplicado: copia `calico-kubeconfig.bak-<timestamp>` + sustituir el campo `token:` por el del Secret, verificando con `sha256sum` que los 4 nodos coinciden **y** con el hash del token del Secret (no basta con que los 4 coincidan entre sí: ver `incidentes/20261015_jellyfin-reproduccion-video-vaapi.md`). Los kubeconfig eran idénticos byte a byte salvo el token. No requiere reiniciar `calico-node` ni los pods en marcha (su sandbox ya existe); sí hay que **rotar los 4 nodos cada vez**, porque los tokens se van desincronizando por pares. Diagnóstico rápido: `kubectl -n multimedia get cronjob` y, si un Job nuevo no arranca, `kubectl describe pod <pod> | sed -n '/Events:/,$p'` antes de culpar al manifiesto o a la PVC. **Si vuelve `FailedCreatePodSandBox` por Calico**, verificar que el kubeconfig aún contiene el token del Secret legacy (`kubectl -n kube-system get secret calico-cni-plugin-token -o jsonpath='{.data.token}'` vs `cat /etc/cni/net.d/calico-kubeconfig | grep token` en cada nodo) y re-aplicar el procedimiento de `03-Aplicaciones.md` previo. A largo plazo, migrar a `TokenRequest` proyectado con rotación automática.
- **Jellyfin 12 — autenticación por API key** (`verificado 2026-10-01` con `jellyfin 12.1.0`): la cabecera **`X-Emby-Token` ya no se acepta** para API keys y devuelve `401`; hay que usar el esquema completo `Authorization: MediaBrowser Token="<key>", Client="…", Device="…", Version="…"`. Medido sobre el mismo token y el mismo endpoint `/System/Info`: `X-Emby-Token` → `401`, `X-Emby-Token` + `X-Emby-Client/Device-Name/Device-Id/Client-Version` → `401`, `Authorization: MediaBrowser Token=…` → `200`. Los CronJobs que hablean con la API (`jellyfin-auto-scan`, `jellyfin-init-libraries`, `archive-ingest`) ya usan la cabecera correcta. **Gotcha con Python `urllib`** (`verificado 2026-12-26`): en `urllib.request.Request(headers={"Authorization": valor})` el valor NO debe incluir el prefijo `Authorization:` (urllib lo añade); incluirlo produce `401` incluso con el token válido, mientras que `MediaBrowser Token=<key>, Client=…, Device=…, Version=…` (sin comillas ni prefijo) da `204` en `/Library/Refresh`. Ojo al diagnosticar: un `401` puede ser **cambio de versión de la API** o token caducado, indistinguibles por el código. Verificar el token contra la tabla `ApiKeys` de `jellyfin.db` ( legible en el host: `lxc exec k8s-worker-1 -- python3 -c "import sqlite3;print(list(sqlite3.connect('file:/srv/k8s-local/jellyfin/data/data/jellyfin.db?mode=ro',uri=True).execute('SELECT Name,AccessToken FROM ApiKeys')))"` ) y compararlo con `kubectl -n multimedia get secret jellyfin-apikey -o jsonpath='{.data.token}' | base64 -d`.
- **Jellyfin — `POST /Library/VirtualFolders` usa parámetros de QUERY**, no cuerpo JSON (`verificado 2026-10-01`): `curl -X POST "http://jellyfin:8096/Library/VirtualFolders?name=Música&collectionType=music&paths=/data/media/music&refreshLibrary=false"`. Un cuerpo JSON válido devuelve `400 {"name":["The name field is required."]}` porque `name` se enlaza desde la query string. Comprobar siempre el estado real con `GET /Library/VirtualFolders`.
- **Scripts útiles** (`scripts/`): `deploy-landing.sh`, `deploy-multimedia.sh` (stack simplificado Jellyfin+qBittorrent+aMule; opcionales `AMULE_WEB_PWD`/`AMULE_EC_PWD`), `multimedia-expose-torrent.sh` (exposición 6881), `amule-expose-p2p.sh` (exposición 4662/4672/4665), `install-multimedia-backup.sh`/`backup-multimedia.sh` (3 apps), `deploy-nodered.sh` (`NODERED_PASSWORD`), `deploy-mariadb.sh` (`MARIADB_*_PASSWORD`), `deploy-telegram-bot.sh` (`TELEGRAM_*`), `deploy-sdr.sh`, `deploy-adguard.sh` (`ADGUARD_USER`/`ADGUARD_PASSWORD_HASH`), `deploy-opencode.sh` (lee `info_sensible/opencode.env`), `deploy-vaultwarden.sh` (lee `info_sensible/vaultwarden.env`), `phone-debloat.sh` (debloat reversible del teléfono), `setup-adb-server.sh` (servidor adb del teléfono en el LXC), `grafana-user.sh`, `ensure-public-dashboard.sh`, `computer_info.sh`. Retirados a `scripts/_retirado/`: `multimedia-wizard.sh`, `multimedia-language.sh`, `multimedia-verify.sh`. IA retirada 2026-11-16: eliminados `deploy-ollama.sh` y `deploy-cluster-ai.sh`.

## Referencias

- [README-TECH.md — Fase 12: Monitoreo y observabilidad](./README-TECH.md#fase-12--monitoreo-y-observabilidad)
- [README-TECH.md — Clave única de acceso web](./README-TECH.md#clave-única-de-acceso-web)
- [README-TECH.md — Web pública (landing)](./README-TECH.md#web-pública-landing)
- Manifiestos: `files/monitoring/grafana-ingress.yaml`, `files/nodered/`, `files/mariadb/`, `files/telegram-bot/`, `files/opencode/`, `files/pdbs/`, `files/networkpolicies/`, `files/landing/`
