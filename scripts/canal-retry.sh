#!/usr/bin/env bash
# Reintenta la prueba del canal local↔pod hasta que vuelva la cuota free.
# Pensado para una automation periódica: si ya se verificó, no hace nada.
# Al primer éxito deja una marca, avisa al escritorio y manda un Telegram.
set -euo pipefail

BASE=http://192.168.1.102:4097
ENV_FILE=$HOME/.config/opencode-canal/server.env
STATE_DIR=$HOME/.cache/canal-retry
FLAG=$STATE_DIR/verificado
LOG=$STATE_DIR/log
TELEGRAM_ENV=/home/elarreglador/D-Lab/info_sensible/telegram.env
OPENCODE_BIN=/home/elarreglador/.opencode/bin/opencode

mkdir -p "$STATE_DIR"
[ -f "$FLAG" ] && exit 0

PW=$(grep -o 'OPENCODE_PASSWORD=.*' "$ENV_FILE" | cut -d= -f2)
AUTH="opencode:$PW"

# Sesión de prueba en la ubicación correcta (idempotente).
curl -s -u "$AUTH" -H 'Content-Type: application/json' \
  -d '{"id":"ses-dlab-canal-test","title":"Prueba del canal D-Lab","location":{"directory":"/home/elarreglador/D-Lab"}}' \
  "$BASE/api/session" >/dev/null || true

printf '%s intento\n' "$(date -Is)" >> "$LOG"
if OPENCODE_PASSWORD="$PW" timeout 600 "$OPENCODE_BIN" \
    --server "$BASE" run --session ses-dlab-canal-test \
    --model opencode/muse-ember-1.1-free \
    "Prueba de cuota del canal: responde solo OK." >> "$LOG" 2>&1; then
  date -Is > "$FLAG"
  notify-send -a "Canal D-Lab" "Canal local↔pod verificado" \
    "La cuota free volvió y el pod ya puede conversar con el agente local." || true
  if [ -f "$TELEGRAM_ENV" ]; then
    set -a; . "$TELEGRAM_ENV"; set +a
    curl -s -o /dev/null \
      --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" \
      --data-urlencode "text=D-Lab: cuota free recuperada y canal local↔pod verificado." \
      "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/sendMessage" || true
  fi
fi
exit 0
