#!/usr/bin/env bash
# Avisa (notificación de escritorio) cuando el pod OpenCode deja peticiones
# nuevas en /home/opencode/cluster-requests/pending.
#
# Pensado para ejecutarse periódicamente desde una automation de OpenCode
# (acción `shell`), o a mano. Mantiene el estado en
# ${XDG_CACHE_HOME:-$HOME/.cache}/pod-queue/seen para no repetir avisos.
#
# La primera ejecución solo toma la foto inicial: no avisa de lo que ya había.
set -euo pipefail

REMOTE_HOST="${POD_QUEUE_HOST:-server}"
PENDING_DIR=/home/opencode/cluster-requests/pending
STATE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/pod-queue"
STATE_FILE="$STATE_DIR/seen"

mkdir -p "$STATE_DIR"

# Lista ordenada de ficheros pendientes; si el pod no responde, no es un error
# (se reintenta en la siguiente pasada sin perder el estado).
if ! listing=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$REMOTE_HOST" \
  "kubectl -n opencode exec deploy/opencode -c opencode -- ls -1 $PENDING_DIR" 2>/dev/null); then
  exit 0
fi

current=$(printf '%s\n' "$listing" | sed '/^$/d' | sort)

if [ ! -f "$STATE_FILE" ]; then
  printf '%s\n' "$current" > "$STATE_FILE"
  exit 0
fi

new=$(comm -13 <(sort "$STATE_FILE") <(printf '%s\n' "$current"))

if [ -n "$new" ]; then
  count=$(printf '%s\n' "$new" | wc -l)
  summary=$(printf '%s\n' "$new" | head -3 | tr '\n' ' ')
  notify-send -a "Pod OpenCode" "Petición nueva del pod ($count)" \
    "${summary}Revisa la cola con el agente local." || true
  printf '%s\n' "$new" >> "$STATE_FILE"
  sort -u -o "$STATE_FILE" "$STATE_FILE"
fi
