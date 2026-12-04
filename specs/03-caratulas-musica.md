# SPEC 03 — Carátulas reales para la música de Jellyfin

> **Estado:** Implementado y verificado (`verificado 2026-11-30`).
> **Fecha:** 2026-11-30
> **Objetivo:** que Jellyfin muestre carátulas de disco en la librería `Música`,
> incluidas las canciones que descargue aMule en el futuro, sin inventar imágenes
> y sin tocar los tags de artista/álbum/título.

## Contexto medido antes del cambio

| Medida | Resultado |
|---|---|
| Ficheros de audio en `/data/media/music` | 249 |
| Álbumes en Jellyfin | 212 |
| Álbumes con imagen principal | **69** (~33 %) |
| Ficheros de imagen sueltos en la librería | **0** |

Las 69 carátulas existentes venían de imágenes **incrustadas** en los MP3: con
cero `cover.jpg`/`folder.jpg` en disco y `EnableInternetProviders: false` en la
librería, Jellyfin no tenía ninguna otra fuente. La documentación oficial
confirma que una imagen externa junto a las canciones **tiene prioridad** sobre
la incrustada y funciona aunque los tags sean malos.

## Decisiones (Señor, 2026-11-30)

1. **Sólo carátulas reales.** Si no hay coincidencia fiable, no se escribe nada.
2. **CronJob sidecar** que rellena las carátulas que falten; cubre el catálogo
   actual y las descargas futuras sin tocar `amule-music-organizer`.
3. **Embeber también** la imagen en los MP3 (frame APIC de portada frontal).
4. **No arreglar tags**: artista/álbum/título quedan como están.

## Alcance

- **Nuevo** `files/multimedia/cover-art.py`: búsqueda, validación, escritura del
  sidecar, incrustado APIC, cache y bloqueo. Se entrega al clúster como
  ConfigMap `music-cover-art-script` en `binaryData` (generado por
  `scripts/deploy-multimedia.sh`), porque `kubectl` corre en DV0 y allí no está
  el repo. Como fichero real se puede compilar y probar en local.
- **Nuevo** `files/multimedia/music-cover-art.yaml`: CronJob `music-cover-art`,
  `10,39 * * * *` (10 min después de `amule-music-organizer`), `Forbid`,
  `activeDeadlineSeconds: 3600`, `runAsUser/Group 1000`, `fsGroup 1000`,
  `readOnlyRootFilesystem: true`, sin privilegios, `nodeSelector` worker,
  `100m/128Mi → 1 CPU/512Mi`. Un initContainer instala `mutagen` en un
  `emptyDir` `/opt/pylibs` (mismo patrón que el wrapper de git en OpenCode), de
  modo que el contenedor principal sigue con el root filesystem de solo lectura.
- **Modificado** `scripts/deploy-multimedia.sh`: aplica ConfigMap + CronJob tras
  `amule-music-organizer`.
- `03-Aplicaciones.md` y `TODO.md` actualizados.

## Cómo funciona

Para cada carpeta `<Artista>/<Álbum>` sin imagen local ni imagen en Jellyfin:

1. Lee tags con `mutagen` (easy). Construye hasta dos pares de búsqueda:
   `(albumartist/artist, album)` de los tags y `(carpeta artista, carpeta álbum)`.
   Se prueban ambos porque un `albumartist` puede estar equivocado (caso real:
   `My Chemical Romance/The Black Parade` traía `albumartist=Soundtrack`).
2. **Primario:** `GET musicbrainz.org/ws/2/release/?query=release:"…" AND
   artistname:"…"&fmt=json&limit=10`, con User-Agent identificativo y
   **1 petición/s**. Acepta sólo si el título normalizado similar ≥ 0,90 y el
   artista aparece en los créditos. Descarga `coverartarchive.org/release/<mbid>/front-500`.
3. **Respaldo:** si no hay coincidencia (o falla la red), iTunes Search API
   (`entity=album`, mismo umbral) con `artworkUrl100` → `600x600bb`.
4. Valida HTTP 200, `Content-Type: image/*`, *magic bytes* JPEG/PNG/WebP y
   tamaño entre 5 KiB y 10 MiB. Escribe `cover.jpg`/`cover.png`/`cover.webp`
   con `os.replace` atómico.
5. Incrusta la misma imagen como **APIC tipo 3 (front cover)** en todos los
   `.mp3` del álbum. Se copia el fichero a un temporal, se modifica con
   `mutagen`, se verifica el frame y se hace `os.replace`. Los tags TPE1/TALB/
   TIT2 quedan intactos; los APIC que no sean portada frontal se conservan.
6. Cache en `/data/media/.cover-art-cache.json`: `ok` no se reintenta nunca;
   `none` se reintenta a los 7 días. **Los fallos de red no se cachean.**
7. Si escribió algo, `POST /Library/Refresh` con la cabecera de Jellyfin 12
   (`Authorization: MediaBrowser Token=…, Client=…, Device=…, Version=…`); un
   fallo aquí no aborta el Job.

## Gotchas descubiertos en la verificación (`verificado 2026-11-30`)

- **MusicBrainz exige User-Agent con contacto.** Sin él devuelve `403` con un
  mensaje de throttling; con él, la WS/2 tarda ~14 s por consulta y respondió
  `502`/`503` y cortes de conexión de forma intermitente. De ahí el respaldo
  iTunes (0,3 s) y el *circuit breaker*: tras 3 fallos de MB el resto de la
  pasada usa sólo iTunes.
- **Los Jobs manuales no respetan `concurrencyPolicy: Forbid` del CronJob.** Un
  Job programado se solapó con las pasadas manuales y ambos se pisaron el cache.
  Añadido `flock` sobre `/data/media/.cover-art.lock`: una sola pasada a la vez.
- **Los fallos de red no deben cachearse como «sin coincidencia»** o la
  biblioteca queda marcada 7 días por un 503 puntual. Corregido en la primera
  revisión del piloto.
- **Jellyfin no siempre detecta un `cover.jpg` nuevo en un álbum ya indexado**
  con un `/Library/Refresh` normal: hay que refrescar el ítem con
  `POST /Items/<id>/Refresh?metadataRefreshMode=None&imageRefreshMode=FullRefresh&replaceAllImages=false`.
  Sin eso, 6 carátulas recién escritas seguían sin aparecer. Con el refresco
  dirigido, las 45 se reconocen.
- **Contar imágenes por API:** `GET /Items?IncludeItemTypes=MusicAlbum&Fields=ImageTags&Limit=1000`.
  Sin `Limit` la respuesta se pagina; con `Limit=0` devuelve 0 ítems. El filtro
  `ImageTypes=Primary` sí da `TotalRecordCount` fiable.

## Verificación (`verificado 2026-11-30`)

```bash
# Despliegue (desde la raíz del repo)
cat files/multimedia/music-cover-art.yaml | ssh server "kubectl apply --dry-run=server -f -"
./scripts/deploy-multimedia.sh        # aplica también ConfigMap + CronJob

# Pasada inmediata
kubectl -n multimedia create job --from=cronjob/music-cover-art covers-manual
kubectl -n multimedia wait --for=condition=complete job/covers-manual --timeout=1800s
kubectl -n multimedia logs job/covers-manual | tail -1

# Carátulas en disco y en Jellyfin
kubectl -n multimedia exec deploy/jellyfin -- find /data/media/music -iname 'cover.*' | wc -l
KEY=$(kubectl -n multimedia get secret jellyfin-apikey -o jsonpath='{.data.token}' | base64 -d)
kubectl -n multimedia exec deploy/jellyfin -- curl -s \
  -H "Authorization: MediaBrowser Token=$KEY, Client=cli, Device=cli, Version=1.0" \
  --get --data-urlencode 'IncludeItemTypes=MusicAlbum' --data-urlencode 'Recursive=true' \
  --data-urlencode 'ImageTypes=Primary' --data-urlencode 'Limit=1000' \
  http://127.0.0.1:8096/Items    # → TotalRecordCount
```

Resultado medido: **45 `cover.*` en disco, 81/212 álbumes con imagen principal
(antes 69), 0 carátulas en disco no reconocidas, 0 ficheros temporales
residuales**. Caso verificado: `ZZ Top/Eliminator` → `cover.jpg` de 112 856 B y
`ZZTop - Sharp Dressed Man.mp3` con APIC tipo 3 de 112 856 B, `TPE1=['ZZ Top']`
y `TALB=['Eliminator']` intactos. Segunda pasada: `0 carátulas, 0 embebidos,
sin coincidencia 0, 213 saltados` (idempotente).

## Expectativas

Con «sólo carátulas reales» no todos los álbumes pueden conseguir portada:
64 de los 140 sin imagen tienen `Unknown Album` o nombres de recopilatorio de
clásica que no emparejan con ningún release. Los que tienen nombre de álbum y
tags utilizables sí se completan. El pipeline cubre también las descargas
futuras: el CronJob corre dos veces por hora, 10 minutos después del organizador.

## Extensión a nivel de canción (2026-11-30, `verificado 2026-11-30`)

El cliente (Jellyfin para Android, Android TV/Fire Stick) muestra el listado de
**canciones**, y la carátula de álbum no llegaba a todas: `GET
/Items/<songId>/Images/Primary` devolvía **404** aunque el álbum tuviera imagen.
El script se amplió con dos fases más, decididas con el Señor el mismo día:

- **Fase 2 — propagación:** para cada álbum con imagen en Jellyfin (81 entonces),
  se toma la imagen local (`cover.jpg`) o se baja de
  `GET /Items/<AlbumId>/Images/Primary` y se incrusta como APIC tipo 3 en **todos**
  sus MP3. Así la imagen propia de cada canción existe en cualquier cliente.
- **Fase 3 — arte del sencillo:** para las canciones sin imagen propia ni de
  álbum, se busca `iTunes Search API?entity=song` con artista+título y el mismo
  umbral (≥0,90), y se incrusta **sólo en ese MP3**. Nunca se escribe `cover.jpg`
  en la carpeta: un recopilatorio no debe heredar la carátula de un solo tema.
  Hay cache separada en `/data/media/.track-art-cache.json` y `ENABLE_SINGLE_ART`
  para poder desactivarla.

Detalles de normalización: `normalize_track()` quita número de pista y prefijo de
artista del título (`"03 - 1892 Tchaikovsky- Waltz…"` → `"waltz of the flowers"`),
y el nombre de fichero admite tanto `Artista - Título` como `Artista-Título`.

**Gotcha importante:** con `/Library/Refresh` (o con `imageRefreshMode=FullRefresh`
y `replaceAllImages=false`) Jellyfin **no** detecta el APIC nuevo en canciones ya
indexadas. El refresco dirigido que funciona es
`POST /Items/<id>/Refresh?metadataRefreshMode=FullRefresh&imageRefreshMode=FullRefresh&replaceAllImages=true&recursive=true`.
El script lo aplica a los ítems modificados y, además, **reconcilia** en cada
pasada los MP3 que ya tienen APIC en disco pero no imagen en Jellyfin (cubre
escrituras de pasadas anteriores).

Mediciones de esta extensión:

| Momento | Canciones con imagen |
|---|---|
| Antes de esta extensión | 34 propias / 99 con alguna fuente |
| Tras propagación + sencillos + reconciliación | **159 propias / 162 con alguna** |

De las 248 canciones, **86 siguen sin imagen**: son casi todas piezas clásicas de
recopilatorios (`Unknown Album`, `100 Masterpieces`, `BBC Radio 2…`) para las que
no existe carátula de sencillo identificable con el umbral estricto. Se mantiene
así la decisión del Señor de **sólo carátulas reales**. Casos verificados:
`ZZTop - La Grange.mp3` y `Rod Stewart - Maggie May.mp3` pasaron a `ImageTags.Primary`
y `/Items/<id>/Images/Primary` → `200 image/jpeg`, con tags TPE1/TALB intactos.
Cero ficheros temporales residuales y ConfigMap sincronizado con el script local.
