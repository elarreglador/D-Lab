#!/usr/bin/env bash
# Despliegue idempotente de Vaultwarden (gestor de claves compatible con
# Bitwarden) en https://vault.elarreglador.eu.
#
# Uso (desde la raíz del repo):
#   ./scripts/deploy-vaultwarden.sh
#
# Variables:
#   KUBECTL_HOST          host con kubectl (server)
#   VAULTWARDEN_ENV_FILE  fichero gitignored con ADMIN_TOKEN
#                         (info_sensible/vaultwarden.env)
#
# Requiere ADMIN_TOKEN en el fichero de entorno. El Secret se crea por stdin;
# la clave no se imprime ni se escribe en el repositorio.
set -euo pipefail

BASE="$(cd "$(dirname "$0")/.." && pwd)"
VG="$BASE/files/vaultwarden"
KUBECTL_HOST="${KUBECTL_HOST:-server}"
NS="vaultwarden"
ENV_FILE="${VAULTWARDEN_ENV_FILE:-$BASE/info_sensible/vaultwarden.env}"
MANIFESTS="pvc.yaml backup-pvc.yaml backup-configmap.yaml backup-cronjob.yaml deployment.yaml service.yaml certificate.yaml ingress.yaml networkpolicy.yaml"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: no existe $ENV_FILE (gitignored). Debe contener ADMIN_TOKEN." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
: "${ADMIN_TOKEN:?ADMIN_TOKEN no definido en $ENV_FILE}"

echo "[1/6] Namespace..."
cat "$VG/namespace.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"

echo
echo "[2/6] Validando manifiestos con --dry-run=server..."
for f in $MANIFESTS; do
  printf '  -> %s ... ' "$f"
  cat "$VG/$f" | ssh "$KUBECTL_HOST" "kubectl apply --dry-run=server -f -"
done

echo
echo "[3/6] Secret por stdin..."
printf 'ADMIN_TOKEN=%s\n' "$ADMIN_TOKEN" \
  | ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic vaultwarden-auth --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"

# SMTP opcional: solo las claves SMTP_* del fichero (nunca se imprimen).
if grep -qE '^SMTP_HOST=' "$ENV_FILE"; then
  printf '  -> SMTP configurado; actualizando Secret vaultwarden-smtp\n'
  grep -E '^SMTP_[A-Z_]+=' "$ENV_FILE" \
    | ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic vaultwarden-smtp --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"
  printf '  -> si cambian las claves: kubectl -n %s rollout restart deploy/vaultwarden\n' "$NS"
else
  printf '  -> AVISO: sin SMTP_HOST en %s; Vaultwarden seguirá sin correo\n' "$ENV_FILE" >&2
fi

echo
echo "[4/6] Aplicando manifiestos..."
for f in $MANIFESTS; do
  printf '  -> %s\n' "$f"
  cat "$VG/$f" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
done

echo
echo "[5/6] Esperando Deployment..."
ssh "$KUBECTL_HOST" "kubectl -n $NS rollout status deploy/vaultwarden --timeout=300s"

echo
echo "[6/6] Esperando certificado..."
for _ in $(seq 1 30); do
  st="$(ssh "$KUBECTL_HOST" "kubectl -n $NS get certificate vaultwarden-elarreglador-eu -o jsonpath='{.status.conditions[?(@.type==\"Ready\")].status}'" 2>/dev/null || true)"
  printf '  certificate Ready=%s\n' "$st"
  [[ "$st" == "True" ]] && break
  sleep 5
done

echo
echo "Listo: https://vault.elarreglador.eu"
echo "El registro está cerrado (SIGNUPS_ALLOWED=false). Para crear la primera"
echo "cuenta, abrir el registro temporalmente según 04-Operaciones.md."
echo "Panel admin: /admin con el ADMIN_TOKEN de $ENV_FILE (no se imprime)."
