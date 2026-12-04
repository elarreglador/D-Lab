#!/usr/bin/env python3
"""Carátulas reales para la librería de música de Jellyfin (specs/03).

Tres fases, todas con imágenes reales y sin tocar tags de artista/álbum/título:

  1. Álbumes sin imagen: MusicBrainz + Cover Art Archive, con respaldo de
     iTunes Search API; escribe cover.jpg/cover.png junto a las canciones.
  2. Propagación: la imagen que ya muestra Jellyfin se incrusta como APIC en
     TODOS los MP3 del álbum, para que los clientes que piden la imagen de la
     canción (/Items/<songId>/Images/Primary) también la vean.
  3. Canciones sin imagen ni de álbum: iTunes Search API con entity=song;
     se incrusta el arte del sencillo SÓLO en ese MP3 (nunca un cover.jpg
     del álbum, para no pintar un recopilatorio con la carátula de un tema).

Los fallos de red NO se cachean como "sin coincidencia": se reintentarán.
"""

import difflib
import fcntl
import json
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mutagen import File as MutagenFile
from mutagen.id3 import APIC, ID3, ID3NoHeaderError

MUSIC_ROOT = Path(os.environ.get("MUSIC_ROOT", "/data/media/music"))
CACHE_PATH = Path(os.environ.get("CACHE_PATH", "/data/media/.cover-art-cache.json"))
TRACK_CACHE_PATH = Path(
    os.environ.get("TRACK_CACHE_PATH", "/data/media/.track-art-cache.json")
)
ENABLE_SINGLE_ART = os.environ.get("ENABLE_SINGLE_ART", "true").lower() != "false"
JELLYFIN_URL = os.environ.get("JELLYFIN_URL", "http://jellyfin:8096")
JELLYFIN_API_KEY = os.environ.get("JELLYFIN_API_KEY", "")
MB_USER_AGENT = os.environ.get(
    "MB_USER_AGENT",
    "DLabMusicCovers/1.0 (https://elarreglador.eu; elarreglador_d-lab@protonmail.com)",
)
LIMIT = int(os.environ.get("LIMIT", "0"))
ALBUM_FILTER = os.environ.get("ALBUM_FILTER", "").lower()
MIN_SCORE = float(os.environ.get("MIN_SCORE", "0.90"))
RETRY_DAYS = int(os.environ.get("RETRY_DAYS", "7"))
MB_FAILURE_LIMIT = 3  # tras este número de fallos, la pasada sigue sólo con iTunes

AUDIO_EXT = {
    ".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".mp4",
    ".wav", ".aac", ".wma", ".aiff", ".ape", ".wv",
}
EMBED_EXT = {".mp3"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
COVER_NAMES = {"cover", "folder", "front", "album", "art", "poster"}
NOISE = re.compile(
    r"\b(remaster(ed)?|deluxe|edition|expanded|anniversary|reissue|disc|cd|"
    r"vol|volume|mono|stereo|original|recording)\b"
)

_last_mb_call = 0.0


def normalize(value):
    """Comparable sin acentos, puntuación ni sufijos de edición."""
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", text.lower())
    text = NOISE.sub(" ", text)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def normalize_track(value, artist=""):
    """Título de canción sin número de pista ni prefijo de artista."""
    text = normalize(value)
    text = re.sub(r"^[\d\s.\-]+", "", text)
    artist_norm = normalize(artist)
    if artist_norm and text.startswith(artist_norm):
        text = text[len(artist_norm):].strip(" -")
    return text


def similarity(left, right):
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right).ratio()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def parse_ts(value):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def throttle():
    """MusicBrainz exige como máximo una petición por segundo."""
    global _last_mb_call
    wait = 1.1 - (time.monotonic() - _last_mb_call)
    if wait > 0:
        time.sleep(wait)
    _last_mb_call = time.monotonic()


def open_url(url, headers, timeout):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout)


def retryable(exc):
    """True si el fallo es transiento y debe reintentarse."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(exc, (urllib.error.URLError, TimeoutError, OSError))


def request_json(url, attempts=3):
    """Devuelve (datos, definitivo). 'definitivo'=False = fallo de red."""
    headers = {"User-Agent": MB_USER_AGENT, "Accept": "application/json"}
    for attempt in range(1, attempts + 1):
        try:
            with open_url(url, headers, 60) as response:
                return json.loads(response.read().decode("utf-8")), True
        except urllib.error.HTTPError as exc:
            if retryable(exc):
                wait = min(int(exc.headers.get("Retry-After", "2")), 10)
                print(f"  HTTP {exc.code} (intento {attempt}/{attempts}); esperando {wait}s")
                time.sleep(wait)
                continue
            print(f"  HTTP {exc.code} en la consulta de metadatos")
            return None, True
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            if attempt < attempts and retryable(exc):
                print(f"  Error de red (intento {attempt}/{attempts}): {exc}")
                time.sleep(2 ** attempt)
                continue
            print(f"  Error de red definitivo: {exc}")
            return None, False
    return None, False


def fetch_image(url, attempts=3):
    """Devuelve (bytes, extensión, mime, definitivo)."""
    headers = {"User-Agent": MB_USER_AGENT}
    for attempt in range(1, attempts + 1):
        try:
            with open_url(url, headers, 45) as response:
                content_type = response.headers.get("Content-Type", "")
                data = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None, None, None, True
            if retryable(exc) and attempt < attempts:
                time.sleep(2 ** attempt)
                continue
            print(f"  HTTP {exc.code} descargando la carátula: {exc}")
            return None, None, None, False
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < attempts:
                print(f"  Error de red (intento {attempt}/{attempts}): {exc}")
                time.sleep(2 ** attempt)
                continue
            print(f"  Error de red definitivo descargando la carátula: {exc}")
            return None, None, None, False

        ext, mime = image_format(data)
        if not ext or not content_type.startswith("image/"):
            print(f"  Respuesta no imagen ({content_type})")
            return None, None, None, True
        if not 5 * 1024 <= len(data) <= 10 * 1024 * 1024:
            print(f"  Imagen de tamaño sospechoso ({len(data)} B)")
            return None, None, None, True
        return data, ext, mime, True
    return None, None, None, False


def read_tags(path):
    try:
        meta = MutagenFile(path, easy=True)
    except Exception:  # noqa: BLE001 - un fichero corrupto no debe parar el Job
        return {}
    return meta.tags if meta and meta.tags else {}


def first_tag(tags, keys):
    for key in keys:
        values = tags.get(key)
        if values:
            value = str(values[0]).strip()
            if value:
                return value
    return ""


def album_dirs():
    for artist_dir in sorted(MUSIC_ROOT.iterdir()):
        if not artist_dir.is_dir() or artist_dir.name.startswith("."):
            continue
        for album_dir in sorted(artist_dir.iterdir()):
            if not album_dir.is_dir() or album_dir.name.startswith("."):
                continue
            if any(p.is_file() and p.suffix.lower() in AUDIO_EXT for p in album_dir.rglob("*")):
                yield album_dir


def has_local_cover(album_dir):
    return any(
        p.is_file() and p.stem.lower() in COVER_NAMES and p.suffix.lower() in IMAGE_EXT
        for p in album_dir.iterdir()
    )


def search_releases(artist, album):
    """Devuelve (MBIDs, definitivo). Sólo acepta título y artista inequívocos."""
    query = 'release:"%s" AND artistname:"%s"' % (
        album.replace('"', "").replace("\\", ""),
        artist.replace('"', "").replace("\\", ""),
    )
    url = "https://musicbrainz.org/ws/2/release/" + urllib.parse.urlencode(
        {"query": query, "fmt": "json", "limit": 10}
    )
    throttle()
    data, definitive = request_json(url)
    if not definitive:
        return [], False
    if not data:
        return [], True

    artist_norm = normalize(artist)
    album_norm = normalize(album)
    candidates = []
    for release in data.get("releases", []):
        title_score = similarity(album_norm, normalize(release.get("title", "")))
        credits = " ".join(
            credit.get("name", "")
            for credit in release.get("artist-credit", [])
            if isinstance(credit, dict)
        )
        credit_norm = normalize(credits)
        artist_ok = bool(artist_norm) and (
            artist_norm in credit_norm or similarity(artist_norm, credit_norm) >= 0.85
        )
        if title_score >= MIN_SCORE and artist_ok:
            candidates.append((title_score, release.get("id")))

    candidates.sort(reverse=True)
    print(
        f"  MusicBrainz: {len(data.get('releases', []))} resultados, "
        f"{len(candidates)} coincidencias fiables"
    )
    return [mbid for _, mbid in candidates[:3] if mbid], True


def search_itunes(artist, album):
    """Respaldo rápido: iTunes Search API con el mismo umbral de confianza."""
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": f"{artist} {album}", "entity": "album", "limit": 10}
    )
    data, definitive = request_json(url)
    if not definitive:
        return None, False
    if not data:
        return None, True

    artist_norm = normalize(artist)
    album_norm = normalize(album)
    for result in data.get("results", []):
        if result.get("wrapperType") != "collection":
            continue
        result_artist = normalize(result.get("artistName", ""))
        result_album = normalize(result.get("collectionName", ""))
        artist_ok = bool(artist_norm) and (
            artist_norm in result_artist or similarity(artist_norm, result_artist) >= 0.85
        )
        if similarity(album_norm, result_album) >= MIN_SCORE and artist_ok:
            artwork = result.get("artworkUrl100", "").replace("100x100bb", "600x600bb")
            if artwork:
                print(f"  iTunes: {result.get('artistName')} — {result.get('collectionName')}")
                image, ext, mime, ok = fetch_image(artwork)
                return (image, ext, mime), ok
    print("  iTunes: sin coincidencias fiables")
    return None, True


def image_format(data):
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg", "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None, None


def has_front_apic(path, image=None):
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return False
    return any(
        isinstance(f, APIC)
        and int(f.type) == 3
        and (image is None or f.data == image)
        for f in tags.getall("APIC")
    )


def embed_apic(mp3_path, image, mime):
    """Añade la portada como APIC sin tocar ningún otro tag, de forma atómica."""
    if has_front_apic(mp3_path, image):
        return False  # ya incrustada con esta misma imagen; no se copia nada
    tmp = mp3_path.with_name(f".{mp3_path.name}.apic-{os.getpid()}")
    shutil.copy2(mp3_path, tmp)
    try:
        try:
            tags = ID3(tmp)
        except ID3NoHeaderError:
            tags = ID3()
        existing = tags.getall("APIC")
        frames = [f for f in existing if not (isinstance(f, APIC) and int(f.type) == 3)]
        frames.append(APIC(encoding=3, mime=mime, type=3, desc="", data=image))
        tags.setall("APIC", frames)
        tags.save(tmp)
        if not has_front_apic(tmp, image):
            raise ValueError("APIC no verificado tras la escritura")
        os.chmod(tmp, mp3_path.stat().st_mode)
        os.replace(tmp, mp3_path)
    except Exception as exc:  # noqa: BLE001 - se informa y se sigue con el siguiente fichero
        tmp.unlink(missing_ok=True)
        print(f"  ERROR embebiendo en {mp3_path.name}: {exc}")
        return False
    return True


def atomic_write(path, data):
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp, 0o664)
    os.replace(tmp, path)


def load_cache(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(cache, path):
    try:
        payload = json.dumps(cache, ensure_ascii=False, indent=2).encode("utf-8")
        atomic_write(path, payload)
    except OSError as exc:
        print(f"  AVISO: no se pudo guardar el cache {path}: {exc}")


def cache_allows(state):
    """Un 'none' se reintenta a los RETRY_DAYS; un 'ok' nunca."""
    if not state:
        return True
    if state.get("status") == "ok":
        return False
    last = parse_ts(state.get("ts"))
    return not (last and datetime.now(timezone.utc) - last < timedelta(days=RETRY_DAYS))


def refresh_item(item_id):
    """Jellyfin no detecta APIC nuevo con un /Library/Refresh normal."""
    url = f"{JELLYFIN_URL}/Items/{item_id}/Refresh?" + urllib.parse.urlencode(
        {
            "metadataRefreshMode": "FullRefresh",
            "imageRefreshMode": "FullRefresh",
            "replaceAllImages": "true",
            "recursive": "true",
        }
    )
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, data=b"", method="POST", headers={"Authorization": auth_header()}),
            timeout=30,
        ) as response:
            return response.status in (200, 204)
    except (urllib.error.URLError, OSError) as exc:
        print(f"  AVISO: no se pudo refrescar el ítem {item_id}: {exc}")
        return False


def trigger_refresh():
    request = urllib.request.Request(
        f"{JELLYFIN_URL}/Library/Refresh",
        data=b"",
        method="POST",
        headers={"Authorization": auth_header(), "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(f"  Refresh de Jellyfin lanzado (HTTP {response.status})")
            return True
    except (urllib.error.URLError, OSError) as exc:
        print(f"  ERROR en el refresh de Jellyfin: {exc}")
        return False


def auth_header():
    return (
        f'MediaBrowser Token="{JELLYFIN_API_KEY}", '
        "Client=cover-art, Device=cover-art, Version=1.0"
    )


def jellyfin_items(item_type, fields, limit):
    url = JELLYFIN_URL + "/Items?" + urllib.parse.urlencode(
        {
            "IncludeItemTypes": item_type,
            "Recursive": "true",
            "Fields": fields,
            "Limit": str(limit),
        }
    )
    try:
        with open_url(url, {"Authorization": auth_header()}, 30) as response:
            return json.loads(response.read().decode("utf-8")).get("Items", [])
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"  AVISO: no se pudo consultar {item_type} de Jellyfin: {exc}")
        return []


def jellyfin_images():
    """Álbumes con imagen: {ruta: (id, tag)} para poder bajar la imagen."""
    result = {}
    for item in jellyfin_items("MusicAlbum", "ImageTags,Path", 1000):
        tag = item.get("ImageTags", {}).get("Primary")
        if tag and item.get("Path"):
            result[item["Path"]] = (item["Id"], tag)
    return result


def jellyfin_songs():
    """Canciones con sus fuentes de imagen (propia y de álbum)."""
    return jellyfin_items(
        "Audio", "ImageTags,AlbumPrimaryImageTag,Name,Artists,Path", 5000
    )


def jellyfin_image_bytes(album_id, tag):
    """Baja de Jellyfin la imagen que ya muestra un álbum."""
    url = f"{JELLYFIN_URL}/Items/{album_id}/Images/Primary"
    if tag:
        url += "?" + urllib.parse.urlencode({"tag": tag})
    try:
        with open_url(url, {"Authorization": auth_header()}, 30) as response:
            content_type = response.headers.get("Content-Type", "")
            data = response.read()
    except (urllib.error.URLError, OSError) as exc:
        print(f"  No se pudo bajar la imagen del álbum {album_id}: {exc}")
        return None, None, None
    ext, mime = image_format(data)
    if not ext or not content_type.startswith("image/"):
        return None, None, None
    return data, ext, mime


def search_itunes_song(artist, title):
    """Arte del sencillo con el mismo umbral estricto que el resto.

    Devuelve ((bytes, ext, mime), definitivo); 'definitivo'=False es fallo de red.
    """
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": f"{artist} {title}", "entity": "song", "limit": 10}
    )
    data, definitive = request_json(url)
    if not definitive:
        return None, False
    if not data:
        return None, True

    artist_norm, title_norm = normalize(artist), normalize_track(title, artist)
    for result in data.get("results", []):
        if result.get("wrapperType") != "track":
            continue
        result_artist = normalize(result.get("artistName", ""))
        result_title = normalize(result.get("trackName", ""))
        artist_ok = bool(artist_norm) and (
            artist_norm in result_artist or similarity(artist_norm, result_artist) >= 0.85
        )
        if similarity(title_norm, result_title) >= MIN_SCORE and artist_ok:
            artwork = result.get("artworkUrl100", "").replace("100x100bb", "600x600bb")
            if artwork:
                print(
                    f"  iTunes canción: {result.get('artistName')} — "
                    f"{result.get('trackName')}"
                )
                image, ext, mime, ok = fetch_image(artwork)
                return (image, ext, mime) if image else None, ok
    print("  iTunes canción: sin coincidencias fiables")
    return None, True


def song_artist_title(path, item):
    """Artista/título del MP3: tags → datos de Jellyfin → nombre del fichero."""
    tags = read_tags(path)
    artists = item.get("Artists") or []
    artist = first_tag(tags, ("artist", "albumartist")) or (artists[0] if artists else "")
    title = first_tag(tags, ("title",)) or item.get("Name", "")
    stem = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", path.stem)
    parts = [p.strip() for p in stem.split(" - ") if p.strip()]
    if len(parts) < 2:
        parts = [p.strip() for p in stem.split("-", 1) if p.strip()]
    if len(parts) >= 2:
        if normalize(artist) in ("", "unknown artist"):
            artist = parts[0]
        if normalize(title) in ("", "unknown"):
            title = parts[-1]
    return artist, title


def acquire_lock():
    """Sólo una pasada a la vez: los Jobs manuales no respetan Forbid del CronJob."""
    handle = CACHE_PATH.with_suffix(".lock").open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def local_cover_image(album_dir):
    """Primera imagen local del álbum, ya validada."""
    for cover in sorted(album_dir.iterdir()):
        if cover.is_file() and cover.stem.lower() in COVER_NAMES and cover.suffix.lower() in IMAGE_EXT:
            try:
                data = cover.read_bytes()
            except OSError as exc:
                print(f"  No se pudo leer {cover}: {exc}")
                continue
            ext, mime = image_format(data)
            if ext:
                return data, ext, mime
    return None, None, None


def propagate_album_art(jf_images, counters, song_by_path, changed_ids):
    """Fase 2: la imagen que ya ve Jellyfin se incrusta en todos los MP3."""
    for path, (album_id, tag) in sorted(jf_images.items()):
        if ALBUM_FILTER and ALBUM_FILTER not in path.lower():
            continue
        album_dir = Path(path)
        if not album_dir.is_dir():
            continue
        image, ext, mime = local_cover_image(album_dir)
        if image is None:
            image, ext, mime = jellyfin_image_bytes(album_id, tag)
            if image is None:
                counters["network"] += 1
                continue
        count = 0
        for audio in sorted(album_dir.rglob("*")):
            if audio.is_file() and audio.suffix.lower() in EMBED_EXT and embed_apic(audio, image, mime):
                count += 1
                item = song_by_path.get(str(audio))
                if item:
                    changed_ids.add(item["Id"])
        if count:
            counters["propagated"] += 1
            counters["embedded"] += count
            print(f"  PROPAGADO: {path.removeprefix(str(MUSIC_ROOT) + '/')} -> {count} MP3")


def single_art(songs, track_cache, counters, changed_ids):
    """Fase 3: arte del sencillo para canciones sin imagen alguna."""
    for item in songs:
        if item.get("ImageTags", {}).get("Primary") or item.get("AlbumPrimaryImageTag"):
            continue  # ya tiene imagen propia o la propagación la acaba de dar
        path = item.get("Path")
        if not path:
            continue
        audio = Path(path)
        if not audio.is_file() or audio.suffix.lower() not in EMBED_EXT:
            continue
        if ALBUM_FILTER and ALBUM_FILTER not in path.lower():
            continue
        if has_front_apic(audio):
            continue
        key = str(audio)
        if not cache_allows(track_cache.get(key)):
            counters["skipped"] += 1
            continue
        artist, title = song_artist_title(audio, item)
        if normalize(artist) in ("", "unknown artist") or normalize(title) in ("", "unknown"):
            counters["no_match"] += 1
            track_cache[key] = {"status": "none", "ts": now_iso()}
            save_cache(track_cache, TRACK_CACHE_PATH)
            continue
        result, definitive = search_itunes_song(artist, title)
        if not definitive:
            counters["network"] += 1
            continue
        if not result:
            counters["no_match"] += 1
            track_cache[key] = {"status": "none", "ts": now_iso()}
            save_cache(track_cache, TRACK_CACHE_PATH)
            continue
        image, ext, mime = result
        if embed_apic(audio, image, mime):
            counters["singles"] += 1
            counters["embedded"] += 1
            changed_ids.add(item["Id"])
            print(f"  SENCILLO: {path.removeprefix(str(MUSIC_ROOT) + '/')} <- {artist} / {title}")
        track_cache[key] = {"status": "ok", "source": "iTunes canción", "ts": now_iso()}
        save_cache(track_cache, TRACK_CACHE_PATH)


def main():
    lock = acquire_lock()
    if lock is None:
        print("Otra pasada de carátulas ya está en curso; saliendo sin cambios")
        sys.exit(0)
    cache = load_cache(CACHE_PATH)
    track_cache = load_cache(TRACK_CACHE_PATH)
    c = {
        "written": 0, "embedded": 0, "propagated": 0, "singles": 0,
        "no_match": 0, "skipped": 0, "failed": 0, "network": 0,
    }
    processed = 0
    mb_failures = 0
    print(
        f"Buscando carátulas en {MUSIC_ROOT} "
        f"(LIMIT={LIMIT or 'ilimitado'}, filtro={ALBUM_FILTER or 'ninguno'}, "
        f"sencillos={'sí' if ENABLE_SINGLE_ART else 'no'})"
    )
    jf_images = jellyfin_images()
    songs = jellyfin_songs()
    song_by_path = {i["Path"]: i for i in songs if i.get("Path")}
    changed_ids = set()
    print(
        f"Jellyfin: {len(jf_images)} álbumes con imagen, {len(songs)} canciones "
        f"({sum(1 for i in songs if i.get('ImageTags', {}).get('Primary'))} con imagen propia)"
    )

    # Reconciliación: APIC ya en disco que Jellyfin no ha indexado (ocurre con
    # ficheros preexistentes y con escrituras de una pasada anterior).
    for item in songs:
        if item.get("ImageTags", {}).get("Primary") or not item.get("Path"):
            continue
        audio = Path(item["Path"])
        if audio.suffix.lower() in EMBED_EXT and audio.is_file() and has_front_apic(audio):
            changed_ids.add(item["Id"])

    # Fase 2 va primero: así la fase 3 ya ve las canciones propagadas.
    propagate_album_art(jf_images, c, song_by_path, changed_ids)

    # Fase 1: álbumes sin imagen (MB/CAA + respaldo iTunes).
    for album_dir in album_dirs():
        rel = str(album_dir.relative_to(MUSIC_ROOT))
        if ALBUM_FILTER and ALBUM_FILTER not in rel.lower():
            continue
        if LIMIT and processed >= LIMIT:
            print(f"Límite de {LIMIT} álbumes procesados alcanzado")
            break
        if has_local_cover(album_dir) or str(album_dir) in jf_images:
            c["skipped"] += 1
            continue
        if not cache_allows(cache.get(rel)):
            c["skipped"] += 1
            continue

        processed += 1
        first_audio = next(
            (p for p in sorted(album_dir.rglob("*")) if p.is_file() and p.suffix.lower() in AUDIO_EXT),
            None,
        )
        if not first_audio:
            continue

        tags = read_tags(first_audio)
        folder_artist, folder_album = album_dir.parent.name, album_dir.name
        # Un tag de albumartist puede estar equivocado ("Soundtrack" en un álbum
        # de My Chemical Romance). Se prueban tags y carpetas por separado.
        pairs = []
        for artist, album in (
            (first_tag(tags, ("albumartist", "artist")), first_tag(tags, ("album",))),
            (folder_artist, folder_album),
        ):
            if normalize(artist) in ("", "unknown artist"):
                continue
            if normalize(album) in ("", "unknown album"):
                continue
            key = (normalize(artist), normalize(album))
            if key not in [(a, b) for a, b, _ in pairs]:
                pairs.append((artist, album, key))
        if not pairs:
            c["no_match"] += 1
            print(f"  SIN COINCIDENCIA: {rel} (sin artista/álbum usable)")
            cache[rel] = {"status": "none", "ts": now_iso()}
            save_cache(cache, CACHE_PATH)
            continue
        print(f"[{rel}] candidatos={[(a, b) for a, b, _ in pairs]}")

        hit = None
        itunes_failed = False
        for artist, album, _ in pairs:
            if mb_failures < MB_FAILURE_LIMIT:
                mbids, mb_ok = search_releases(artist, album)
                if not mb_ok:
                    mb_failures += 1
                    c["network"] += 1
                    if mb_failures == MB_FAILURE_LIMIT:
                        print("  AVISO: MusicBrainz degradado; el resto de la pasada usa iTunes")
                for mbid in mbids if mb_ok else []:
                    image, ext, mime, caa_ok = fetch_image(
                        f"https://coverartarchive.org/release/{mbid}/front-500"
                    )
                    if not caa_ok:
                        c["network"] += 1
                        break
                    if image:
                        hit = (image, ext, mime, "Cover Art Archive", mbid)
                        break
            if hit:
                break
            result, itunes_ok = search_itunes(artist, album)
            if not itunes_ok:
                c["network"] += 1
                itunes_failed = True
                break
            if result:
                image, ext, mime = result
                hit = (image, ext, mime, "iTunes Search API", "itunes")
                break

        if not hit:
            if itunes_failed:
                print("  RED: iTunes no respondió; sin cache, se reintentará")
                continue
            c["no_match"] += 1
            print(f"  SIN COINCIDENCIA: {rel}")
            cache[rel] = {"status": "none", "ts": now_iso()}
            save_cache(cache, CACHE_PATH)
            continue

        image, ext, mime, source, ref = hit
        try:
            atomic_write(album_dir / f"cover{ext}", image)
        except OSError as exc:
            c["failed"] += 1
            print(f"  ERROR escribiendo la carátula en {rel}: {exc}")
            continue
        c["written"] += 1
        print(f"  CARÁTULA: {rel} <- {source} ({ref}, cover{ext}, {len(image)} B)")

        for audio in sorted(album_dir.rglob("*")):
            if audio.is_file() and audio.suffix.lower() in EMBED_EXT and embed_apic(audio, image, mime):
                c["embedded"] += 1
                print(f"    EMBEBIDO: {audio.name}")

        cache[rel] = {"status": "ok", "source": source, "ref": ref, "ts": now_iso()}
        save_cache(cache, CACHE_PATH)

    # Fase 3.
    if ENABLE_SINGLE_ART:
        single_art(songs, track_cache, c, changed_ids)

    changed = c["written"] or c["embedded"] or c["singles"] or bool(changed_ids)
    refreshed = 0
    for item_id in changed_ids:
        if refresh_item(item_id):
            refreshed += 1
    if refreshed:
        print(f"Refresco dirigido de {refreshed} canciones")
    if changed and not trigger_refresh():
        print("  AVISO: no se pudo disparar el refresh; lo hará jellyfin-auto-scan")
    print(
        f"Resumen: {c['written']} carátulas, {c['embedded']} MP3 embebidos "
        f"({c['propagated']} álbumes propagados, {c['singles']} sencillos), "
        f"{c['no_match']} sin coincidencia, {c['skipped']} saltados, "
        f"{c['network']} fallos de red, {c['failed']} errores"
    )
    sys.exit(1 if c["failed"] else 0)


if __name__ == "__main__":
    main()
