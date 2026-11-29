#!/bin/bash
# Despliegue idempotente de OpenCode remoto: sandbox de proyectos nuevos que
# corre en el cluster y se expone en https://opencode.elarreglador.eu.
#
# El pod NO tiene ServiceAccount, NO alcanza el API de Kubernetes (CIDR
# 10.96.0.0/12 excluido), ni la LAN (192.168.1.0/24), ni WireGuard
# (10.8.0.0/24). Solo DNS del cluster + HTTP/HTTPS a Internet.
#
# Ejecutar desde la raíz del repo.
#
# Uso:
#   ./scripts/deploy-opencode.sh
#
# Variables de entorno (valor por defecto entre paréntesis):
#   KUBECTL_HOST  (server) host con kubectl configurado contra el cluster
#   OPENCODE_ENV_FILE (info_sensible/opencode.env) fichero gitignored
#
# Requiere info_sensible/opencode.env (gitignored, 600) con:
#   OPENCODE_PASSWORD=<contraseña larga>
# El Secret opencode-auth se crea por stdin, sin escribir la clave en el repo.

set -euo pipefail

BASE="$(cd "$(dirname "$0")/.." && pwd)"
DG="$BASE/files/opencode"
KUBECTL_HOST="${KUBECTL_HOST:-server}"
NS="opencode"
ENV_FILE="${OPENCODE_ENV_FILE:-$BASE/info_sensible/opencode.env}"
MANIFESTS="pvc.yaml configmap.yaml deployment.yaml service.yaml certificate.yaml ingress.yaml networkpolicy.yaml"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: no existe $ENV_FILE (gitignored). Debe contener OPENCODE_PASSWORD." >&2
  exit 1
fi

# Cargar la contraseña solo en el entorno de este proceso.
# shellcheck disable=SC1090
set -a
. "$ENV_FILE"
set +a
: "${OPENCODE_PASSWORD:?OPENCODE_PASSWORD no definida en $ENV_FILE}"

echo "[1/6] Namespace..."
cat "$DG/namespace.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"

echo
echo "[2/6] Validando manifiestos con --dry-run=server..."
for f in $MANIFESTS; do
  printf '  -> %s ... ' "$f"
  cat "$DG/$f" | ssh "$KUBECTL_HOST" "kubectl apply --dry-run=server -f -"
done

echo
echo "[3/6] Secrets (por stdin)..."
cat "$ENV_FILE" | ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic opencode-auth --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"
PROV_FILE="$BASE/info_sensible/provisioner.env"
if [[ -f "$PROV_FILE" ]]; then
  cat "$PROV_FILE" | ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic provisioner-auth --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"
else
  echo "AVISO: no hay $PROV_FILE; el pod no podrá usar el MCP de aprovisionamiento." >&2
fi

echo
echo "[4/6] Aplicando manifiestos..."
for f in $MANIFESTS; do
  printf '  -> %s\n' "$f"
  cat "$DG/$f" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
done

echo
# PROJECTS.md y opencode.jsonc se montan con subPath: sin el hash el servidor
# seguiría usando las instrucciones antiguas tras cambiar el ConfigMap.
CFG_SUM="$(sha256sum "$DG/configmap.yaml" | cut -d' ' -f1)"
echo "[5/6] Rollout si cambió la configuración (sha256 $CFG_SUM)..."
ssh "$KUBECTL_HOST" "kubectl -n $NS patch deployment opencode --type=merge -p '{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"opencode.config.sha256\":\"$CFG_SUM\"}}}}}'"

echo
echo "[6/6] Esperando Deployment y certificado..."
ssh "$KUBECTL_HOST" "kubectl -n $NS rollout status deploy/opencode --timeout=300s"

echo
for i in $(seq 1 30); do
  st="$(ssh "$KUBECTL_HOST" "kubectl -n $NS get certificate opencode-elarreglador-eu -o jsonpath='{.status.conditions[?(@.type==\"Ready\")].status}'" 2>/dev/null || true)"
  printf '  certificate Ready=%s\n' "$st"
  [[ "$st" == "True" ]] && break
  sleep 5
done

echo
echo "Listo. Abrir https://opencode.elarreglador.eu y entrar con la contraseña de $ENV_FILE."
echo "PRERREQUISITO: el registro DNS de opencode.elarreglador.eu debe apuntar al ingress."
echo "Tras el primer acceso, conectar OpenCode Console desde la web UI (/connect)."
