#!/usr/bin/env python3
"""Descomprime comprimidos terminados en los inboxes y los enruta a Jellyfin.

CronJob independiente (no modifica amule-inbox-router ni amule-music-organizer):
  1. Detecta comprimidos completos y estables en los inboxes configurados.
  2. Valida el listado con 7zz antes de extraer (anti zip-slip y anti zip-bomb).
  3. Extrae en /stage (emptyDir local, sin iowait de NFS), incluidos anidados
     hasta MAX_DEPTH y archivos divididos en varias partes.
  4. Clasifica por tipo: películas, series (SxxExxx) y música (ID3/nombre),
     y mueve cada fichero a /data/media mediante shutil.move.
  5. Sólo si /stage queda sin medios, borra el comprimido y sus partes y
     lanza POST /Library/Refresh en Jellyfin.

Los fallos de contenido (cifrado, CRC, partes incompletas, límite excedido)
son "blandos": conservan el original, avisan por Telegram y no hacen fallar
el Job, para no disparar KubeJobFailed cada 10 minutos por un .rar con clave.
Los fallos de infraestructura (7zz ausente, /data o /stage no escribibles,
token de Jellyfin rechazado) sí devuelven código de salida 1.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# --- Configuración (env, con valores por defecto del cluster) -----------------
INBOXES = [
    Path(p.strip())
    for p in os.environ.get(
        "ARCHIVE_INBOXES",
        "/data/amule/incoming,/data/torrents,/data/torrents/inbox,/data/media/movies",
    ).split(",")
    if p.strip()
]
MOVIES_ROOT = Path(os.environ.get("MOVIES_ROOT", "/data/media/movies"))
TV_ROOT = Path(os.environ.get("TV_ROOT", "/data/media/tv"))
MUSIC_ROOT = Path(os.environ.get("MUSIC_ROOT", "/data/media/music"))
STAGE = Path(os.environ.get("STAGE_ROOT", "/stage"))
SEVENZ = os.environ.get("SEVENZ", "/opt/tools/7zz-wrapper")
JELLYFIN_URL = os.environ.get("JELLYFIN_URL", "http://jellyfin:8096")
JELLYFIN_API_KEY = os.environ.get("JELLYFIN_API_KEY", "")
TELEGRAM_URL = os.environ.get("TELEGRAM_URL", "http://telegram-bot.pods.svc:8080/notify")
STATE_FILE = Path(os.environ.get("STATE_FILE", "/data/.archive-ingest-state.json"))

STABLE_SECONDS = int(os.environ.get("STABLE_SECONDS", "120"))
MAX_UNCOMPRESSED = int(os.environ.get("MAX_UNCOMPRESSED", str(18 * 1024**3)))
MAX_ENTRIES = int(os.environ.get("MAX_ENTRIES", "5000"))
MAX_DEPTH = int(os.environ.get("MAX_DEPTH", "2"))
EXTRACT_TIMEOUT = int(os.environ.get("EXTRACT_TIMEOUT", "2700"))
MAX_LEN = 120

# --- Extensiones -------------------------------------------------------------
COMPOUND_EXT = ("tar.gz", "tar.bz2", "tar.xz")
ARCHIVE_EXT = tuple(sorted(
    ("rar", "zip", "7z", "tar", "tgz", "tbz2", "txz") + COMPOUND_EXT,
    key=len,
    reverse=True,
))

VIDEO_EXT = {
    ".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".mpg", ".mpeg",
    ".m2ts", ".ts", ".vob", ".ogm", ".ogx", ".divx", ".xvid", ".rm",
    ".rmvb", ".asf", ".3gp", ".flv", ".webm", ".mxf",
}
AUDIO_EXT = {
    ".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".wav",
    ".aac", ".wma", ".aiff", ".ape", ".wv",
}
SUBTITLE_EXT = {".srt", ".sub", ".ass", ".ssa", ".vtt"}

# Mismos tokens y patrones que amule-inbox-router, sin tocar ese CronJob.
TECH_TOKENS = {
    "bdrip", "brrip", "dvdrip", "hdrip", "webrip", "web", "webdl",
    "hdtv", "dvd", "bluray", "bd", "remux", "cam", "telesync",
    "screener", "workprint", "korsub", "hc", "hq", "dvd5", "dvd9", "rip",
    "480p", "540p", "576p", "720p", "1080p", "1080i", "1440p", "2160p",
    "4k", "uhd", "8k", "fhd", "hd", "sd",
    "x264", "x265", "h264", "h265", "hevc", "avc", "xvid", "divx",
    "mpeg2", "vc1", "theora", "av1", "vp9", "aac", "ac3", "eac3", "dd",
    "ddp", "dts", "dtshd", "truehd", "atmos", "flac", "mp3", "opus", "pcm",
    "dd51", "dd70", "6ch", "2ch", "51", "70",
    "ita", "eng", "esp", "lat", "spa", "fre", "ger", "por", "cat",
    "und", "vost", "sub", "subs", "dual", "multi", "dub", "dubbed",
    "subbed", "castellano", "ingles", "espanol", "spanish", "english",
    "hdts", "remastered", "remasteriz", "remasterizada", "proper",
    "repack", "limited", "extended", "unrated", "imax", "complete",
    "coloc", "telecine", "netflix", "amazon", "hulu", "disney", "hbo",
    "max", "paramount", "peacock", "apple", "tv",
    "www", "com", "org", "net", "info",
}
STOP_TOKENS = {"by", "and"}
BAD_CHARS = re.compile(r'[\\/:*?"<>|]')
YEAR_BRACKET = re.compile(r"[\(\[]\s*((?:19|20)\d{2})\s*[\)\]]")
YEAR_LOOSE = re.compile(r"\b((?:19|20)\d{2})\b")
PAREN_CUT = re.compile(r"[\(\[]")
EPISODE_RE = re.compile(r"(?i)(?:[._\-\s]|^)s(\d{1,2})e(\d{1,3})(?:\b|[._\-\s])")
EPISODE_ALT_RE = re.compile(r"(?i)(?:temporada|season)\s*(\d{1,2})\s*(?:episodio|episode|x)\s*(\d{1,3})")
EPISODE_X_RE = re.compile(r"(?i)(?:^|[._\-\s])(\d{1,2})x(\d{2})(?:\b|[._\-\s])")


# --- Utilidades de red (solo HTTP interno, stdlib) ----------------------------
def http_post(url, payload=None, headers=None, timeout=10):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", "replace")


def notify_telegram(text):
    """Aviso best-effort: un fallo de notificación nunca rompe el pipeline."""
    try:
        code, _ = http_post(TELEGRAM_URL, {"text": text[:3500]}, timeout=10)
        print("  AVISO Telegram enviado (HTTP {})".format(code))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print("  AVISO: no se pudo avisar por Telegram: {}".format(exc))


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state):
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, STATE_FILE)
    except OSError as exc:
        print("  AVISO: no se pudo guardar {}: {}".format(STATE_FILE, exc))


def report_error(state, path, reason):
    """Avisa una vez por archivo hasta que cambie su tamaño o mtime."""
    key = str(path)
    fingerprint = "{}:{}".format(
        path.stat().st_size if path.exists() else 0,
        int(path.stat().st_mtime) if path.exists() else 0,
    )
    if state.get(key) == fingerprint:
        print("  ERROR (ya avisado): {} -> {}".format(path.name, reason))
        return
    state[key] = fingerprint
    print("  ERROR: {} -> {}".format(path.name, reason))
    notify_telegram(
        "archive-ingest: {}\nMotivo: {}".format(path.name, reason)
    )
    save_state(state)


# --- Detección de comprimidos y multi-partes ---------------------------------
def is_incomplete_sibling(path):
    """Los sufijos temporales de descarga (.part, .!qB) nunca tocan el fichero final."""
    full = path.name.lower()
    bases = (full, full.rsplit(".", 1)[0])
    for candidate in path.parent.iterdir():
        name = candidate.name.lower()
        # <nombre.ext>.part / <nombre.ext>.!qB indican descarga aún en curso
        if any(name == b + ".part" or name.startswith(b + ".part.") for b in bases):
            return True
        if any(name == b + ".!qb" for b in bases):
            return True
    return False


def archive_group(path):
    """Devuelve (key, part_number, is_primary) para un fichero de comprimido.

    key agrupa el archivo principal y todos sus volúmenes en una carpeta:
      foo.rar + foo.r00/.r01       -> (dir, "foo", "rar")
      foo.part01.rar .. partNN.rar -> (dir, "foo", "rar")
      foo.zip.001 .. .NNN          -> (dir, "foo", "zip")
      foo.001 .. .NNN              -> (dir, "foo", None)
    """
    low = path.name.lower()
    parent = path.parent
    for ext in ARCHIVE_EXT:
        suffix = "." + ext
        if low.endswith(suffix):
            stem = path.name[: -(len(suffix))]
            match = re.search(r"^(.*)\.part(\d+)$", stem, re.IGNORECASE)
            if match:
                # foo.part01.rar -> orden 0, foo.part02.rar -> orden 1, ...
                return (str(parent), match.group(1).lower(), ext), int(match.group(2)) - 1, True
            return (str(parent), stem.lower(), ext), 0, True
    match = re.match(r"^(.*)\.([rz]\d{2})$", path.name, re.IGNORECASE)
    if match:
        # Los volúmenes .r00/.z01 van DESPUÉS del principal (.rar/.zip).
        stem, number = match.group(1), int(match.group(2)[1:])
        ext = next(
            (e for e in ARCHIVE_EXT if (parent / (stem + "." + e)).is_file()),
            "rar",
        )
        return (str(parent), stem.lower(), ext), number + 1, False
    match = re.match(r"^(.*)\.(\d{3})$", path.name)
    if match:
        stem, number = match.group(1), int(match.group(2))
        for ext in ARCHIVE_EXT:
            if stem.lower().endswith("." + ext):
                # foo.zip.001 -> orden 0, foo.zip.002 -> orden 1, ...
                return (str(parent), stem[: -(len(ext) + 1)].lower(), ext), number - 1, number == 1
        return (str(parent), stem.lower(), None), number - 1, number == 1
    return None


def is_stable(path, now):
    try:
        stat = path.stat()
    except OSError:
        return False, "no se pudo leer"
    if stat.st_size <= 0:
        return False, "fichero vacío"
    if now - stat.st_mtime < STABLE_SECONDS:
        return False, "aún se está escribiendo"
    if is_incomplete_sibling(path):
        return False, "descarga incompleta (.part/.!qB)"
    size_before = stat.st_size
    time.sleep(0.5)
    try:
        if path.stat().st_size != size_before:
            return False, "tamaño cambiando"
    except OSError:
        return False, "no se pudo leer"
    return True, None


def find_groups():
    """Descubre grupos de comprimidos en los inboxes, sin seguir symlinks."""
    groups = {}
    seen = set()
    for inbox in INBOXES:
        if not inbox.is_dir():
            continue
        for root, dirs, files in os.walk(inbox, followlinks=False):
            dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
            for name in sorted(files):
                if name.startswith("."):
                    continue
                path = Path(root) / name
                if path.is_symlink():
                    continue
                real = path.resolve()
                if real in seen:
                    continue
                info = archive_group(path)
                if info is None:
                    continue
                seen.add(real)
                key, part, primary = info
                entry = groups.setdefault(key, {"parts": {}, "primary": None})
                entry["parts"][part] = path
                # En series .part01.rar/.part02.rar todos son "primary";
                # el que hay que pasar a 7zz es siempre el volumen 0.
                if primary and part == 0:
                    entry["primary"] = path
    return groups


def check_parts(entry):
    """Verifica que las partes estén contiguas y estables; devuelve (primary, error)."""
    parts = entry["parts"]
    primary = entry["primary"]
    if primary is None:
        return None, "no se encontró el fichero principal del comprimido"
    numbers = sorted(parts)
    if numbers != list(range(len(numbers))):
        return None, "faltan partes del comprimido (índices {})".format(
            ", ".join(str(n) for n in numbers)
        )
    return primary, None


# --- Extracción segura con 7zz ------------------------------------------------
def run_7z(args):
    return subprocess.run(
        [SEVENZ] + args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        timeout=EXTRACT_TIMEOUT,
        check=False,
    )


def inspect_archive(archive):
    """Valida el listado antes de extraer: cifrado, rutas y tamaño total."""
    result = run_7z(["l", "-slt", str(archive)])
    if result.returncode != 0:
        return "7zz no pudo leer el archivo (¿corrupto o RAR no soportado?)"
    encrypted = False
    count = 0
    total = 0
    path = None
    archive_path = str(archive)
    in_archive_header = True  # el primer bloque describe el propio archivo
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("Path = "):
            path = line[7:]
        elif line.startswith("Type = "):
            # Confirma que estamos en la cabecera del archivo (no una entrada).
            in_archive_header = True
        elif line.startswith("Size = "):
            try:
                total += int(line[7:])
            except ValueError:
                pass
        elif line == "Encrypted = +":
            encrypted = True
        elif line == "":
            if path and not in_archive_header and path not in (".", ".."):
                count += 1
                normalized = path.replace("\\", "/")
                if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
                    return "ruta absoluta en el archivo: {}".format(path)
                if ".." in normalized.split("/"):
                    return "ruta con '..' en el archivo: {}".format(path)
            # Un bloque vacío cierra la cabecera del archivo; lo siguiente son entradas.
            if in_archive_header and path:
                in_archive_header = False
            path = None
    # Última entrada si la salida no termina en línea vacía.
    if path and not in_archive_header and path not in (".", ".."):
        count += 1
        normalized = path.replace("\\", "/")
        if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
            return "ruta absoluta en el archivo: {}".format(path)
        if ".." in normalized.split("/"):
            return "ruta con '..' en el archivo: {}".format(path)
    if encrypted:
        return "archivo cifrado (contraseña no soportada)"
    if count > MAX_ENTRIES:
        return "demasiados ficheros ({} > {})".format(count, MAX_ENTRIES)
    if total > MAX_UNCOMPRESSED:
        return "tamaño descomprimido excede el límite ({:.1f} GiB)".format(
            total / 1024**3
        )
    return None


def strip_symlinks(directory):
    """Elimina symlinks extraídos antes de recorrer el árbol."""
    for root, dirs, files in os.walk(directory, followlinks=False):
        for name in list(dirs) + list(files):
            candidate = Path(root) / name
            if candidate.is_symlink():
                candidate.unlink()
                dirs[:] = [d for d in dirs if d != name]


def extract_once(archive, dest):
    error = inspect_archive(archive)
    if error:
        return error
    dest.mkdir(parents=True, exist_ok=True)
    result = run_7z(["x", "-y", "-p-", "-o" + str(dest), str(archive)])
    if result.returncode != 0:
        detail = (result.stdout + "\n" + result.stderr).strip().splitlines()
        tail = " | ".join(detail[-3:])[:400]
        return "7zz falló ({}): {}".format(result.returncode, tail)
    strip_symlinks(dest)
    return None


def extract_nested(directory, state, errors, depth=1):
    """Descomprime comprimidos anidados hasta MAX_DEPTH y borra el contenedor."""
    if depth > MAX_DEPTH:
        return
    nested = []
    for root, dirs, files in os.walk(directory, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
        for name in files:
            path = Path(root) / name
            if path.is_symlink() or archive_group(path) is None:
                continue
            nested.append(path)
    for archive in nested:
        dest = archive.parent / ("." + archive.name + ".extracted")
        error = extract_once(archive, dest)
        if error:
            report_error(state, archive, "anidado: " + error)
            errors.append(error)
            continue
        archive.unlink()
        print("  EXTRAÍDO anidado: {}".format(archive.name))
        extract_nested(dest, state, errors, depth + 1)


# --- Nombres, metadatos y destinos -------------------------------------------
def title_case(text):
    return " ".join(w[0].upper() + w[1:] for w in text.split(" ") if w)


def parse_release_name(stem):
    """Extrae (título, año) de un nombre de release, igual que el router."""
    text = stem.replace("_", " ")
    year = None
    match = YEAR_BRACKET.search(text)
    if match:
        year = match.group(1)
        text = text[: match.start()] + " " + text[match.end() :]
    else:
        match = YEAR_LOOSE.search(text)
        if match:
            year = match.group(1)
            text = text[: match.start()] + " " + text[match.end() :]
    text = re.sub(r"[\(\[]\s*[\)\]]", " ", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"^[\s\-_.\)\]]+|[\s\-_.\)\]]+$", "", text)
    cut = PAREN_CUT.search(text)
    if cut and text[: cut.start()].strip():
        text = text[: cut.start()]
    words = []
    for token in re.split(r"[.\s_\-]+", text):
        low = token.lower().strip("()[]")
        if not low:
            continue
        if low in STOP_TOKENS or low in TECH_TOKENS:
            break
        if low.isdigit() and len(low) >= 3:
            if words:
                break
            words.append(token)
            continue
        words.append(BAD_CHARS.sub("", token))
    title = re.sub(r"\s{2,}", " ", " ".join(words)).strip()
    if not title:
        return None, None
    title = title_case(title)
    if year and year in title:
        year = None
    return title[:MAX_LEN].strip(" ."), year


def find_episode(text):
    """Detecta SxxExxx, Temporada X Episodio Y o XxYY; devuelve (serie, temp, ep)."""
    for pattern in (EPISODE_RE, EPISODE_ALT_RE, EPISODE_X_RE):
        match = pattern.search(text)
        if match:
            season, episode = int(match.group(1)), int(match.group(2))
            prefix = text[: match.start()]
            title, _ = parse_release_name(prefix)
            return title, season, episode
    return None


def clean_name(value, fallback):
    text = "".join(
        ch for ch in value
        if ch.isprintable() and unicodedata.category(ch)[0] != "C"
    )
    text = re.sub(r'[\\/:*?"<>|]', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if text in ("", ".", "..") or text.startswith("-"):
        text = fallback
    return text[:MAX_LEN].strip(" .") or fallback


def decode_id3_text(data):
    if not data:
        return ""
    encoding, body = data[0], data[1:]
    codec = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(encoding, "utf-8")
    try:
        text = body.decode(codec)
    except (UnicodeDecodeError, LookupError):
        text = body.decode("latin-1", "replace")
    return text.replace("\x00", "").strip()


def read_id3v2(path):
    try:
        with path.open("rb") as fh:
            header = fh.read(10)
            if len(header) < 10 or header[:3] != b"ID3":
                return {}
            size = (
                (header[6] & 0x7F) << 21
                | (header[7] & 0x7F) << 14
                | (header[8] & 0x7F) << 7
                | (header[9] & 0x7F)
            )
            remaining = min(size, max(0, path.stat().st_size - 10))
            tags = {}
            while remaining >= 10:
                frame_id = fh.read(4)
                if len(frame_id) < 4 or frame_id == b"\x00" * 4:
                    break
                raw_size = fh.read(4)
                if len(raw_size) < 4:
                    break
                frame_size = int.from_bytes(raw_size, "big")
                fh.read(2)
                if frame_size <= 0 or frame_size > remaining:
                    break
                text = decode_id3_text(fh.read(frame_size))
                remaining -= 10 + frame_size
                if frame_id == b"TPE1" and text:
                    tags["artist"] = text
                elif frame_id == b"TALB" and text:
                    tags["album"] = text
                elif frame_id == b"TIT2" and text:
                    tags["title"] = text
            return tags
    except OSError:
        return {}


def read_id3v1(path):
    try:
        size = path.stat().st_size
        if size < 128:
            return {}
        with path.open("rb") as fh:
            fh.seek(size - 128)
            tag = fh.read(128)
        if len(tag) < 128 or tag[:3] != b"TAG":
            return {}
        tags = {}
        for key, start, end in (("title", 3, 33), ("artist", 33, 63), ("album", 63, 93)):
            value = tag[start:end].split(b"\x00")[0].decode("latin-1", "replace").strip()
            if value:
                tags[key] = value
        return tags
    except OSError:
        return {}


def audio_tags(path, parent_hint, release_hint=""):
    tags = read_id3v2(path) or read_id3v1(path)
    origin = "tags"
    if not tags.get("artist"):
        # Sin ID3: probar "Artista - Título" en el fichero y, si no, en el
        # nombre del comprimido (útil para FLAC sin tags).
        for source in (path.stem, release_hint):
            stem = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", source)
            for separator in (" - ", " \u2013 ", " \u2014 ", " _ "):
                artist, found, title = stem.partition(separator)
                if found and artist.strip() and title.strip():
                    tags = {**{"artist": artist.strip(), "title": title.strip()}, **tags}
                    origin = "filename"
                    break
            if tags.get("artist"):
                break
    album_fallback = parent_hint
    if not album_fallback and release_hint:
        for separator in (" - ", " \u2013 ", " \u2014 ", " _ "):
            _, found, rest = release_hint.partition(separator)
            if found:
                album_fallback = rest
                break
    artist = clean_name(tags.get("artist", ""), "Unknown Artist")
    album = clean_name(tags.get("album", "") or album_fallback, "Unknown Album")
    return artist, album, origin


def resolve_target(directory, name, size):
    candidate = directory / name
    if not candidate.exists() and not candidate.is_symlink():
        return candidate, None
    try:
        if candidate.stat().st_size == size:
            return None, "ya movido"
    except OSError:
        pass
    stem, dot, ext = name.partition(".")
    index = 2
    while True:
        candidate = directory / "{}-{}{}{}".format(stem, index, dot, ext)
        if not candidate.exists():
            return candidate, "colision"
        index += 1


def move_file(src, dest_dir, name, stats):
    """Mueve un fichero de /stage a /data/media y ajusta permisos NFS."""
    try:
        size = src.stat().st_size
    except OSError as exc:
        stats["failed"] += 1
        print("  ERROR stat {}: {}".format(src.name, exc))
        return None
    target, reason = resolve_target(dest_dir, name, size)
    if target is None:
        stats["skipped"] += 1
        print("  SALTADO [{}]: {}".format(reason, src.name))
        return None
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(target))
        os.chmod(target, 0o664)
    except OSError as exc:
        stats["failed"] += 1
        print("  ERROR moviendo {}: {}".format(src.name, exc))
        return None
    stats["moved"] += 1
    note = " [{}]".format(reason) if reason else ""
    print("  MOVIDO: {} -> {}{}".format(src.name, target, note))
    return target


def stage_hint(path):
    """Nombre de carpeta útil para álbum/serie cuando no hay tags."""
    parent = path.parent.name
    if not parent or parent in (".", "stage") or parent.startswith("."):
        return ""
    # g-<hash> es el directorio temporal del stage, no un nombre de álbum.
    if re.match(r"(?i)^g-[0-9a-f]{8,}$", parent):
        return ""
    if re.match(r"(?i)^(cd|disc|dvd|disk)\s*\d*$", parent):
        return ""
    return parent


def classify_and_move(stage_dir, stats, release_hint=""):
    """Recorre /stage y envía cada medio a su librería de Jellyfin."""
    files = []
    for root, dirs, names in os.walk(stage_dir, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
        # Las carpetas "Sample"/"Proof" no se indexan en Jellyfin.
        relative = Path(root).relative_to(stage_dir)
        if any(part.lower() in ("sample", "samples", "proof", "extras") for part in relative.parts):
            for name in names:
                (Path(root) / name).unlink()
            continue
        for name in sorted(names):
            path = Path(root) / name
            if path.is_symlink():
                continue
            ext = path.suffix.lower()
            if re.search(r"(?i)(?:^|[._\-\s])sample(?:$|[._\-\s])", path.stem):
                path.unlink()
                continue
            if ext in VIDEO_EXT or ext in AUDIO_EXT or ext in SUBTITLE_EXT:
                files.append(path)
            else:
                # NFO, SFV, carátulas sueltas, .part residuales, etc.
                path.unlink()
    if not files:
        return

    # 1) Vídeo: series primero, después películas; subtítulos siguen al vídeo.
    videos = [p for p in files if p.suffix.lower() in VIDEO_EXT]
    video_targets = {}
    for path in videos:
        # Solo el nombre del fichero: la carpeta padre dentro del stage puede ser
        # el dir temporal (g-<hash>) o un envoltorio del release y ensucia el título.
        episode = find_episode(path.stem) or find_episode(path.name)
        if episode and episode[0]:
            series, season, number = episode
            dest_dir = TV_ROOT / clean_name(series, "Unknown Series") / "Season {:02d}".format(season)
            new_name = "{} - S{:02d}E{:02d}{}".format(
                clean_name(series, "Unknown Series"), season, number, path.suffix
            )
        else:
            title, year = parse_release_name(path.stem)
            if title:
                new_name = "{} ({}){}".format(title, year, path.suffix) if year else "{}{}".format(title, path.suffix)
                dest_dir = MOVIES_ROOT
            else:
                new_name = path.name
                dest_dir = MOVIES_ROOT
                print("  AVISO: nombre no interpretable, se conserva: {}".format(path.name))
        target = move_file(path, dest_dir, new_name, stats)
        if target:
            video_targets[path.stem.lower()] = target

    for path in [p for p in files if p.suffix.lower() in SUBTITLE_EXT]:
        base = re.sub(r"\.(?:" + "|".join(sub[1:] for sub in SUBTITLE_EXT) + r")$", "", path.name, flags=re.I)
        video = video_targets.get(base.lower())
        if video:
            move_file(path, video.parent, video.stem + path.suffix, stats)
        else:
            move_file(path, MOVIES_ROOT, path.name, stats)

    # 2) Audio: ID3v2 -> ID3v1 -> "Artista - Título" -> carpeta -> desconocido.
    for path in [p for p in files if p.suffix.lower() in AUDIO_EXT]:
        artist, album, origin = audio_tags(path, stage_hint(path), release_hint)
        dest_dir = MUSIC_ROOT / artist / album
        move_file(path, dest_dir, path.name, stats)
        print("    [{} -> {}/{}]".format(origin, artist, album))


# --- Flujo principal ---------------------------------------------------------
def trigger_jellyfin_refresh():
    # Jellyfin 12 exige el esquema MediaBrowser completo (verificado 2026-10-01).
    # En urllib.Request(headers=...) el valor NO debe incluir el prefijo
    # "Authorization:" (lo añade urllib); incluirlo provoca HTTP 401.
    auth = "MediaBrowser Token={}, Client=archive-ingest, Device=archive-ingest, Version=1.0".format(
        JELLYFIN_API_KEY
    )
    try:
        code, body = http_post(
            JELLYFIN_URL + "/Library/Refresh",
            headers={"Authorization": auth, "Content-Type": "application/json"},
            timeout=30,
        )
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError("Jellyfin /Library/Refresh no respondió: {}".format(exc))
    if code not in (200, 204):
        raise RuntimeError("Jellyfin /Library/Refresh devolvió HTTP {}: {}".format(code, body[:200]))
    print("  REFRESH Jellyfin: HTTP {} (indexación en segundo plano)".format(code))


def main():
    if not Path(SEVENZ).is_file():
        print("ERROR: no existe {} (falló el initContainer)".format(SEVENZ))
        return 1
    for directory in (MOVIES_ROOT, TV_ROOT, MUSIC_ROOT, STAGE):
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print("ERROR: no se puede crear {}: {}".format(directory, exc))
            return 1

    state = load_state()
    groups = find_groups()
    stats = {"groups": 0, "extracted": 0, "moved": 0, "skipped": 0, "failed": 0, "deleted": 0}
    print("Archive ingest {} | {} grupos de comprimidos".format(
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), len(groups)
    ))

    for key, entry in sorted(groups.items()):
        parts = [p for _, p in sorted(entry["parts"].items())]
        # Estabilidad de TODAS las partes antes de juzgar si faltan volúmenes:
        # durante una descarga multi-parte las piezas no llegan en orden.
        now = time.time()
        unstable = None
        for part in parts:
            stable, reason = is_stable(part, now)
            if not stable:
                unstable = (part, reason)
                break
        if unstable:
            print("  PENDIENTE: {} ({})".format(unstable[0].name, unstable[1]))
            stats["skipped"] += 1
            continue

        primary, part_error = check_parts(entry)
        if part_error:
            report_error(state, parts[0], part_error)
            stats["failed"] += 1
            continue
        if primary is None:
            # Sólo hay volúmenes (.r00/.001) y aún no ha llegado el principal.
            print("  PENDIENTE: falta el fichero principal de {}".format(parts[0].name))
            stats["skipped"] += 1
            continue

        stats["groups"] += 1
        stage_dir = STAGE / ("g-" + hashlib.sha256(str(key).encode()).hexdigest()[:12])
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        print("PROCESANDO: {} ({} partes)".format(primary.name, len(parts)))
        error = extract_once(primary, stage_dir)
        if error:
            report_error(state, primary, error)
            shutil.rmtree(stage_dir, ignore_errors=True)
            stats["failed"] += 1
            continue
        stats["extracted"] += 1
        nested_errors = []
        extract_nested(stage_dir, state, nested_errors)
        if nested_errors:
            report_error(state, primary, "falló un comprimido anidado")
            shutil.rmtree(stage_dir, ignore_errors=True)
            stats["failed"] += 1
            continue

        classify_and_move(stage_dir, stats, primary.stem)
        leftover = [
            str(p.relative_to(stage_dir))
            for p in stage_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in (VIDEO_EXT | AUDIO_EXT | SUBTITLE_EXT)
        ]
        if leftover:
            report_error(state, primary, "quedaron ficheros sin clasificar en /stage: " + ", ".join(leftover[:5]))
            shutil.rmtree(stage_dir, ignore_errors=True)
            stats["failed"] += 1
            continue
        shutil.rmtree(stage_dir, ignore_errors=True)
        for part in parts:
            try:
                part.unlink()
                stats["deleted"] += 1
            except OSError as exc:
                report_error(state, part, "no se pudo borrar tras extraer: {}".format(exc))
        print("  BORRADO: {} (+{} partes)".format(primary.name, len(parts) - 1))
        for part in parts:
            state.pop(str(part), None)
        save_state(state)

    print("Resumen: {} grupos, {} extraídos, {} movidos, {} saltados, {} errores, {} borrados".format(
        stats["groups"], stats["extracted"], stats["moved"],
        stats["skipped"], stats["failed"], stats["deleted"]
    ))
    if stats["moved"]:
        try:
            trigger_jellyfin_refresh()
        except RuntimeError as exc:
            print("ERROR infraestructura: {}".format(exc))
            return 1
    # Los errores de contenido ya se avisaron por Telegram y conservan el original.
    return 0


if __name__ == "__main__":
    sys.exit(main())
