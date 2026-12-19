#!/bin/sh
# Cliente Vaultwarden del agente. Uso:
#   vaultwarden-agent.sh session       # inicia sesión si hace falta y desbloquea; imprime BW_SESSION
#   vaultwarden-agent.sh bw <args...>  # ejecuta bw con la sesión desbloqueada
#
# Las credenciales llegan por entorno (VAULTWARDEN_AGENT_EMAIL,
# VAULTWARDEN_AGENT_PASSWORD, VAULTWARDEN_SERVER_URL). Nunca se imprimen.
set -eu

# bw vive en .toolchain/bin (PATH del agente) o .local/bin; no siempre está en
# el PATH de un shell no interactivo.
PATH="/home/opencode/.toolchain/bin:/home/opencode/.local/bin:$PATH"
export PATH

# ~/.config no es escribible en el pod; el CLI guarda ahí su data.json.
BW_DIR="${BITWARDENCLI_APPDATA_DIR:-/home/opencode/.local/share/bitwarden-cli}"
mkdir -p "$BW_DIR"
export BITWARDENCLI_APPDATA_DIR="$BW_DIR"

SERVER="${VAULTWARDEN_SERVER_URL:-https://vault.elarreglador.eu}"
: "${VAULTWARDEN_AGENT_EMAIL:?falta VAULTWARDEN_AGENT_EMAIL}"
: "${VAULTWARDEN_AGENT_PASSWORD:?falta VAULTWARDEN_AGENT_PASSWORD}"

configure_server() {
  bw config server "$SERVER" >/dev/null 2>&1 || true
}

open_session() {
  configure_server
  if ! bw login --check >/dev/null 2>&1; then
    bw login --passwordenv VAULTWARDEN_AGENT_PASSWORD "$VAULTWARDEN_AGENT_EMAIL" >/dev/null
  fi
  bw unlock --passwordenv VAULTWARDEN_AGENT_PASSWORD --raw
}

case "${1:-}" in
  session)
    open_session
    ;;
  bw)
    shift
    [ "$#" -gt 0 ] || { echo "uso: $0 bw <args...>" >&2; exit 2; }
    BW_SESSION="$(open_session)" exec bw "$@"
    ;;
  *)
    echo "uso: $0 session | bw <args...>" >&2
    exit 2
    ;;
esac
