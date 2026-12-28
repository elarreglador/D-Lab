#!/usr/bin/env python3
"""
CronJob: Cuentos para dormir.

Busca automáticamente en YouTube cuentos infantiles para dormir,
filtra contenido inadecuado (lobos, monstruos, brujas, madrastras
malvadas, bestias, terror, etc.) usando subtítulos/transcripción
(priorizando castellano), y mueve a la ruta final solo los que
pasan todos los filtros:

    /data/media/cuentos-para-dormir/<Autor>/<Cuento>.mp4

Si no hay subtítulos ni comentarios accesibles, se descarga el
vídeo igualmente para que el usuario lo revise manualmente.

Tras la descarga lanza POST /Library/Refresh en Jellyfin para que
indexe los nuevos cuentos inmediatamente.

Ejecuta sin escribir en el filesystem raíz (readOnlyRootFilesystem);
yt-dlp se instala vía initContainer en un emptyDir montado en /opt/yt-dlp.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------
ROOT = Path(os.environ.get("CUENTOS_ROOT", "/data/media/cuentos-para-dormir"))
STATE_FILE = ROOT / ".cuentos-estado.json"
YTDLP = os.environ.get("YTDLP", "/opt/yt-dlp/bin/yt-dlp")
JELLYFIN_URL = os.environ.get("JELLYFIN_URL", "http://jellyfin:8096")
JELLYFIN_API_KEY = os.environ.get("JELLYFIN_API_KEY", "")
YOUTUBE_EMAIL = os.environ.get("YOUTUBE_EMAIL", "")
YOUTUBE_PASSWORD = os.environ.get("YOUTUBE_PASSWORD", "")
MAX_POR_TERMINO = int(os.environ.get("MAX_POR_TERMINO", "3"))
MAX_DURACION_SEG = int(os.environ.get("MAX_DURACION_SEG", "1800"))  # 30 min max

TERMINOS = [
    "cuentos para dormir niños español",
    "cuentos infantiles para dormir",
    "cuentos para dormir bebés",
    "cuentos para dormir cortos",
    "cuentos para dormir tranquilos",
    "cuentos para dormir clásicos",
]

PALABRAS_PROHIBIDAS = [
    "lobo", "lobos", "lobo feroz", "lobo malo",
    "monstruo", "monstruos",
    "bruja", "brujas",
    "madrastra", "madrastra malvada",
    "bestia", "bestias",
    "terror", "oscuro", "oscuridad", "miedo", "pesadilla", "pesadillas",
    "escalofrío", "escalofrios", "grito", "gritos",
    "asustar", "asustados", "espantoso", "espantosa",
    "horrendo", "horrenda", "siniestro", "siniestra", "tenebroso", "tenebrosa",
]

# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def log(msg):
    print(msg, flush=True)


def cargar_estado():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {"descargados": [], "descartados": []}
    return {"descargados": [], "descartados": []}


def guardar_estado(estado):
    ROOT.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8")


def sanitizar_ruta(nombre):
    """Devuelve un nombre seguro para usar como directorio de autor o fichero.
    Elimina el @ inicial si lo tiene (nombre de canal de YouTube sin @).
    """
    nombre = re.sub(r'^@+', '', nombre)  # quitar @ inicial
    nombre = re.sub(r'[<>:"/\\|?*]', "", nombre)
    nombre = re.sub(r"\s+", " ", nombre).strip()
    return nombre[:90] or "desconocido"


def contiene_prohibido(texto):
    if not texto:
        return False
    t = texto.lower()
    for p in PALABRAS_PROHIBIDAS:
        if p in t:
            return True
    return False


def yt_dlp_json(args, cwd=None):
    """Ejecuta yt-dlp devolviendo el stdout parseado como JSON (una línea por objeto)."""
    cmd = [YTDLP] + args
    log(f"  yt-dlp: {' '.join(cmd[:4])} ... (args={len(cmd)})")
    resultado = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=300)
    if resultado.returncode != 0:
        log(f"  ERROR yt-dlp (rc={resultado.returncode}):")
        for linea in resultado.stderr.strip().splitlines()[-8:]:
            log(f"    {linea}")
        return []
    objetos = []
    for linea in resultado.stdout.strip().splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            objetos.append(json.loads(linea))
        except json.JSONDecodeError:
            continue
    return objetos


def buscar_candidatos(termino):
    """
    Busca en YouTube sin descargar vídeo. Devuelve lista de dicts con
    id, title, uploader, duration, url, description.
    """
    args = [
        "--skip-download",
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        f"ytsearch{MAX_POR_TERMINO}:{termino}",
    ]
    datos = yt_dlp_json(args)
    candidatos = []
    for d in datos:
        vid = d.get("id")
        if not vid:
            continue
        dur = d.get("duration") or 0
        if dur > MAX_DURACION_SEG:
            continue
        candidatos.append({
            "id": vid,
            "title": d.get("title") or "",
            "uploader": d.get("uploader") or "desconocido",
            "duration": dur,
            "url": f"https://www.youtube.com/watch?v={vid}",
        })
    return candidatos


def obtener_subtitulos(video_id, tmpdir):
    """
    Intenta obtener subtítulos/transcripción del vídeo sin descargar
    el vídeo completo. Prioriza castellano, acepta manuales y
    automáticos. Devuelve el texto extraído o cadena vacía si no hay.
    """
    out_tmpl = str(tmpdir / f"subs-{video_id}")
    args = [
        YTDLP,
        "--skip-download",
        "--write-auto-subs",
        "--write-subs",
        "--sub-lang", "es",
        "--sub-format", "srt",
        "--output", out_tmpl,
        "--no-warnings",
    ]
    if YOUTUBE_EMAIL and YOUTUBE_PASSWORD:
        args += ["-u", YOUTUBE_EMAIL, "-p", YOUTUBE_PASSWORD]
    args.append(f"https://www.youtube.com/watch?v={video_id}")
    resultado = subprocess.run(args, cwd=tmpdir, capture_output=True, text=True, timeout=300)
    if resultado.returncode != 0:
        # No hay subtítulos disponibles o falló la descarga
        return ""

    # Buscar fichero de subtítulos generado (.es.srt, .srt, etc.)
    for f in sorted(tmpdir.glob(f"subs-{video_id}*")):
        if f.suffix.lower() in (".srt", ".vtt", ".ttml"):
            try:
                texto = f.read_text(encoding="utf-8", errors="ignore")
                # Extraer solo el texto de las líneas de diálogo (saltarse
                # números de secuencia y timestamps)
                lineas = []
                for linea in texto.splitlines():
                    linea = linea.strip()
                    if not linea:
                        continue
                    if linea.isdigit():
                        continue
                    if "-->" in linea:
                        continue
                    if linea.startswith("<?") or linea.startswith("<"):
                        continue
                    lineas.append(linea)
                return " ".join(lineas)
            except Exception:
                continue
    return ""


def obtener_descripcion(video_id, tmpdir):
    """Intenta obtener solo la descripción del vídeo (sin descargar vídeo)."""
    out_tmpl = str(tmpdir / f"info-{video_id}")
    args = [
        YTDLP,
        "--skip-download",
        "--write-info-json",
        "--output", out_tmpl,
        "--no-warnings",
    ]
    if YOUTUBE_EMAIL and YOUTUBE_PASSWORD:
        args += ["-u", YOUTUBE_EMAIL, "-p", YOUTUBE_PASSWORD]
    args.append(f"https://www.youtube.com/watch?v={video_id}")
    resultado = subprocess.run(args, cwd=tmpdir, capture_output=True, text=True, timeout=300)
    if resultado.returncode != 0:
        return ""
    for f in tmpdir.glob(f"info-{video_id}*.info.json"):
        try:
            datos = json.loads(f.read_text(encoding="utf-8"))
            return datos.get("description", "") or ""
        except Exception:
            continue
    return ""


def limpiar_temporales(tmpdir, video_id, prefijos=("temp-", "subs-", "info-")):
    """Borra todos los ficheros temporales de un vídeo."""
    for pref in prefijos:
        for f in tmpdir.glob(f"{pref}{video_id}*"):
            f.unlink(missing_ok=True)


def descargar_video(video_id, destino_mp4, tmpdir):
    """Descarga el vídeo en buena calidad directamente a la ruta final."""
    destino_mp4.parent.mkdir(parents=True, exist_ok=True)
    out_tmpl = str(destino_mp4.with_suffix(""))
    args = [
        YTDLP,
        "-f", "bestvideo+bestaudio/best",
        "--merge-output-format", "mp4",
        "--output", out_tmpl,
        "--no-warnings",
    ]
    if YOUTUBE_EMAIL and YOUTUBE_PASSWORD:
        args += ["-u", YOUTUBE_EMAIL, "-p", YOUTUBE_PASSWORD]
    args.append(f"https://www.youtube.com/watch?v={video_id}")
    resultado = subprocess.run(args, cwd=tmpdir, capture_output=True, text=True, timeout=600)
    if resultado.returncode != 0:
        log(f"  ERROR descargando final {video_id}: rc={resultado.returncode}")
        for linea in resultado.stderr.strip().splitlines()[-6:]:
            log(f"    {linea}")
        return False
    if destino_mp4.exists():
        return True
    for f in destino_mp4.parent.glob(destino_mp4.stem + ".*"):
        if f.suffix.lower() in (".mp4", ".mkv", ".webm"):
            try:
                shutil.move(str(f), str(destino_mp4))
                return True
            except Exception:
                return False
    return False


def jellyfin_refresh():
    """Lanza POST /Library/Refresh en Jellyfin usando Python (sin depender de curl)."""
    if not JELLYFIN_API_KEY:
        log("  AVISO: JELLYFIN_API_KEY vacío, saltando /Library/Refresh")
        return
    import urllib.request
    auth = f'MediaBrowser Token="{JELLYFIN_API_KEY}", Client=deploy, Device=deploy, Version="1.0"'
    req = urllib.request.Request(
        f"{JELLYFIN_URL}/Library/Refresh",
        data=b"",
        method="POST",
        headers={"Authorization": auth},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            log(f"  Jellyfin /Library/Refresh -> HTTP {resp.status}")
    except Exception as e:
        log(f"  ERROR llamando a Jellyfin: {e}")


# ---------------------------------------------------------------------------
# Flujo principal
# ---------------------------------------------------------------------------

def main():
    log("=== Cuentos para dormir: inicio ===")
    log(f"Raíz: {ROOT}")
    log(f"yt-dlp: {YTDLP}")
    log(f"Máx. candidatos por término: {MAX_POR_TERMINO}")
    log(f"Máx. duración: {MAX_DURACION_SEG}s ({MAX_DURACION_SEG // 60} min)")

    if not shutil.which(YTDLP) and not Path(YTDLP).exists():
        log(f"ERROR: yt-dlp no encontrado en {YTDLP}")
        sys.exit(1)

    ROOT.mkdir(parents=True, exist_ok=True)
    estado = cargar_estado()
    descargados = set(estado.get("descargados", []))
    descartados = set(estado.get("descartados", []))

    tmpdir = Path("/tmp/cuentos-tmp")
    tmpdir.mkdir(parents=True, exist_ok=True)

    nuevos = 0
    n_descartados = 0
    ya_existentes = 0
    sin_subtitulos = 0

    for termino in TERMINOS:
        log(f"\nBuscando: {termino}")
        candidatos = buscar_candidatos(termino)
        log(f"  {len(candidatos)} candidatos (tras filtro de duración)")

        for c in candidatos:
            vid = c["id"]

            # Ya procesado (descargado o descartado)
            if vid in descargados or vid in descartados:
                log(f"  Ya procesado: {c['title']} [{vid}] -> omitiendo")
                ya_existentes += 1
                continue

            # Comprobar si ya existe fichero en disco
            autor = sanitizar_ruta(c["uploader"])
            titulo = sanitizar_ruta(c["title"])
            destino = ROOT / autor / f"{titulo}.mp4"
            if destino.exists():
                log(f"  Ya existe en disco: {c['title']} [{vid}] -> omitiendo")
                descargados.add(vid)
                ya_existentes += 1
                continue

            # 1. Obtener subtítulos/transcripción (prioriza castellano)
            subtitulos = obtener_subtitulos(vid, tmpdir)

            # 2. Obtener descripción como contexto adicional
            descripcion = obtener_descripcion(vid, tmpdir)

            # 3. Analizar texto: subtítulos + descripción + título
            texto_completo = " ".join([c["title"], descripcion, subtitulos])

            # 4. Filtrar contenido prohibido
            if contiene_prohibido(c["title"]) or contiene_prohibido(texto_completo):
                log(f"  DESCARTADO (contenido prohibido): {c['title']} [{vid}]")
                n_descartados += 1
                descartados.add(vid)
                limpiar_temporales(tmpdir, vid)
                continue

            # 5. Si hay subtítulos, el vídeo pasa el filtro de texto
            if subtitulos:
                log(f"  OK (subtítulos OK, sin contenido prohibido): {c['title']} [{vid}] -> {autor}/")
            else:
                # Sin subtítulos: se descarga igualmente para revisión manual
                log(f"  AVISO (sin subtítulos accesibles): {c['title']} [{vid}] -> se descarga para revisión manual")
                sin_subtitulos += 1

            # 6. Descargar vídeo a la ruta final
            log(f"  Descargando: {c['title']} [{vid}] -> {autor}/")
            if descargar_video(vid, destino, tmpdir):
                log(f"  Guardado: {destino}")
                nuevos += 1
                descargados.add(vid)
            else:
                log(f"  ERROR: no se pudo descargar {vid}")
                n_descartados += 1
                descartados.add(vid)

            # Limpiar temporales de este vídeo
            limpiar_temporales(tmpdir, vid)

    # Limpiar temporales restantes
    for f in tmpdir.glob("*"):
        f.unlink(missing_ok=True)

    # Guardar estado: descargados Y descartados (para no reintentar)
    estado["descargados"] = sorted(descargados)
    estado["descartados"] = sorted(descartados)
    guardar_estado(estado)

    log(f"\n=== Resumen: {nuevos} nuevos, {n_descartados} descartados, "
        f"{sin_subtitulos} sin subtítulos (descargados para revisión), "
        f"{ya_existentes} ya existentes ===")

    if nuevos > 0:
        jellyfin_refresh()
    else:
        log("No hay descargas nuevas; no se refresca Jellyfin.")

    log("=== Fin ===")


if __name__ == "__main__":
    main()
