#!/bin/bash
# Despliegue idempotente del API de aprovisionamiento de proyectos para OpenCode.
#
# El agente de OpenCode no tiene ServiceAccount ni acceso al API de Kubernetes:
# habla con este servicio por MCP (ClusterIP fijo 10.108.0.50:8080) y el API,
# con un Role limitado al namespace 'projects', crea/borra los recursos.
#
# Ejecutar desde la raíz del repo.
#
# Uso:
#   ./scripts/deploy-provisioner.sh
#
# Variables de entorno (valor por defecto entre paréntesis):
#   KUBECTL_HOST (server) host con kubectl configurado contra el cluster
#
# Requiere info_sensible/provisioner.env (gitignored, 600) con:
#   PROVISION_API_TOKEN=<token largo>
# El Secret se crea por stdin, sin escribir la clave en el repo.

set -euo pipefail

BASE="$(cd "$(dirname "$0")/.." && pwd)"
DG="$BASE/files/provisioner"
KUBECTL_HOST="${KUBECTL_HOST:-server}"
ENV_FILE="$BASE/info_sensible/provisioner.env"
MANIFESTS="rbac.yaml configmap.yaml deployment.yaml service.yaml networkpolicy.yaml projects-policy.yaml"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: no existe $ENV_FILE (gitignored). Debe contener PROVISION_API_TOKEN." >&2
  exit 1
fi

# Cargar el token solo en el entorno de este proceso.
# shellcheck disable=SC1090
set -a
. "$ENV_FILE"
set +a
: "${PROVISION_API_TOKEN:?PROVISION_API_TOKEN no definida en $ENV_FILE}"

echo "[1/7] Namespaces..."
cat "$DG/namespace.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"

echo
echo "[2/7] PV/PVC NFSv4 y directorio de artefactos (idempotente)..."
# La raíz de /vol-storage es root:root 755. Un Job efímero crea el subdirectorio
# y lo entrega a 10001:10001 (UID del API y de los pods web). El Job es inmutable:
# se borra ANTES de validar, para que un Apply fallido no bloquee el siguiente.
ssh "$KUBECTL_HOST" "kubectl -n provisioner delete job init-artifact-dir --ignore-not-found --wait=false"
for f in nfs-volumes.yaml init-artifact-dir.yaml; do
  printf '  -> validando %s ... ' "$f"
  cat "$DG/$f" | ssh "$KUBECTL_HOST" "kubectl apply --dry-run=server -f -"
done
cat "$DG/nfs-volumes.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$DG/init-artifact-dir.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
ssh "$KUBECTL_HOST" "kubectl -n provisioner wait --for=condition=complete job/init-artifact-dir --timeout=120s"
ssh "$KUBECTL_HOST" "kubectl -n provisioner delete job init-artifact-dir --ignore-not-found --wait=false"

echo
echo "[3/7] Validando manifiestos con --dry-run=server..."
for f in $MANIFESTS; do
  printf '  -> %s ... ' "$f"
  cat "$DG/$f" | ssh "$KUBECTL_HOST" "kubectl apply --dry-run=server -f -"
done

echo
echo "[4/7] Secret provisioner-auth (por stdin) en provisioner y opencode..."
for ns in provisioner opencode; do
  cat "$ENV_FILE" | ssh "$KUBECTL_HOST" "kubectl -n $ns create secret generic provisioner-auth --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"
done

echo
echo "[5/7] Aplicando manifiestos..."
for f in $MANIFESTS; do
  printf '  -> %s\n' "$f"
  cat "$DG/$f" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
done

echo
# api.py se monta con subPath: kubelet no refresca el fichero. La anotación con
# el hash del ConfigMap provoca el rollout solo cuando cambia el código.
CODE_SUM="$(sha256sum "$DG/configmap.yaml" | cut -d' ' -f1)"
echo "[6/7] Rollout si cambió api.py (sha256 $CODE_SUM)..."
ssh "$KUBECTL_HOST" "kubectl -n provisioner patch deployment provisioner --type=merge -p '{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"provisioner.code.sha256\":\"$CODE_SUM\"}}}}}'"

echo
echo "[7/7] Esperando Deployment y comprobando salud..."
ssh "$KUBECTL_HOST" "kubectl -n provisioner rollout status deploy/provisioner --timeout=300s"
ssh "$KUBECTL_HOST" "kubectl -n provisioner exec deploy/provisioner -- wget -qO- http://127.0.0.1:8080/healthz"

echo
echo "Listo. API en http://10.108.0.50:8080/mcp (solo desde el pod de OpenCode)."
echo "Ahora reaplique OpenCode para que cargue la config MCP y las instrucciones:"
echo "  ./scripts/deploy-opencode.sh"
