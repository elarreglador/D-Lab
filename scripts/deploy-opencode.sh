#!/bin/bash
# Despliegue idempotente de OpenCode remoto: sandbox de proyectos nuevos que
# corre en el cluster y se expone en https://opencode.elarreglador.eu.
#
# El pod NO tiene ServiceAccount, NO alcanza el API de Kubernetes, ni la LAN,
# ni WireGuard. Excepciones: provisioner `10.108.0.50:8080`, Node-RED
# `nodered.pods.svc:1880` (`flows.read`+`flows.write`, no K8s), DNS e Internet.
#
# Ejecutar desde la raíz del repo.
#
# Uso:
#   ./scripts/deploy-opencode.sh
#
# Variables de entorno (valor por defecto entre paréntesis):
#   KUBECTL_HOST  (server) host con kubectl configurado contra el cluster
#   OPENCODE_ENV_FILE (info_sensible/opencode.env) fichero gitignored
#   NODERED_AGENT_ENV_FILE (info_sensible/nodered-agent.env) fichero gitignored
#
# Requiere OPENCODE_PASSWORD=<contraseña larga> en OPENCODE_ENV_FILE.
# Requiere NODERED_OPENCODE_PASSWORD=<contraseña larga> para usuario Node-RED
# `opencode`, en entorno o NODERED_AGENT_ENV_FILE. Crea `nodered-agent-auth`
# por stdin; no escribe la clave en el repo ni la imprime. Debe coincidir con
# `NODERED_OPENCODE_PASSWORD` usada por scripts/deploy-nodered.sh.
# `nodered-admin-skill` se crea desde files/opencode/skills/nodered-admin y
# `cluster-requests-skill` desde files/opencode/skills/cluster-requests.

set -euo pipefail

BASE="$(cd "$(dirname "$0")/.." && pwd)"
DG="$BASE/files/opencode"
SKILL_DIR="$DG/skills/nodered-admin"
SKILL_CR_DIR="$DG/skills/cluster-requests"
KUBECTL_HOST="${KUBECTL_HOST:-server}"
NS="opencode"
ENV_FILE="${OPENCODE_ENV_FILE:-$BASE/info_sensible/opencode.env}"
NODERED_AGENT_ENV_FILE="${NODERED_AGENT_ENV_FILE:-$BASE/info_sensible/nodered-agent.env}"
MANIFESTS="pvc.yaml configmap.yaml deployment.yaml service.yaml certificate.yaml ingress.yaml networkpolicy.yaml"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: no existe $ENV_FILE (gitignored). Debe contener OPENCODE_PASSWORD." >&2
  exit 1
fi

# Cargar contraseñas solo en el entorno de este proceso. No imprimir.
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
if [[ -f "$NODERED_AGENT_ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  . "$NODERED_AGENT_ENV_FILE"
fi
set +a
: "${OPENCODE_PASSWORD:?OPENCODE_PASSWORD no definida en $ENV_FILE}"
: "${NODERED_OPENCODE_PASSWORD:?NODERED_OPENCODE_PASSWORD no definida en entorno o $NODERED_AGENT_ENV_FILE}"

if [[ ! -f "$SKILL_DIR/SKILL.md" || ! -f "$SKILL_DIR/scripts/nodered-admin.mjs" ]]; then
  echo "ERROR: falta $SKILL_DIR/SKILL.md o scripts/nodered-admin.mjs" >&2
  exit 1
fi

if [[ ! -f "$SKILL_CR_DIR/SKILL.md" ]]; then
  echo "ERROR: falta $SKILL_CR_DIR/SKILL.md" >&2
  exit 1
fi

nodered_admin_skill_manifest() {
  printf 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: nodered-admin-skill\n  namespace: %s\ndata:\n' "$NS"
  printf '  SKILL.md: |\n'
  sed 's/^/    /' "$SKILL_DIR/SKILL.md"
  printf '  nodered-admin.mjs: |\n'
  sed 's/^/    /' "$SKILL_DIR/scripts/nodered-admin.mjs"
}

cluster_requests_skill_manifest() {
  printf 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: cluster-requests-skill\n  namespace: %s\ndata:\n' "$NS"
  printf '  SKILL.md: |\n'
  sed 's/^/    /' "$SKILL_CR_DIR/SKILL.md"
}

echo "[1/7] Namespace..."
cat "$DG/namespace.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"

echo
echo "[2/7] Validando manifiestos con --dry-run=server..."
for f in $MANIFESTS; do
  printf '  -> %s ... ' "$f"
  cat "$DG/$f" | ssh "$KUBECTL_HOST" "kubectl apply --dry-run=server -f -"
done
# Skill sin secretos: validar ConfigMap generado sin mostrar contenido secreto.
printf '  -> nodered-admin-skill ... '
nodered_admin_skill_manifest | ssh "$KUBECTL_HOST" "kubectl apply --dry-run=server -f -" >/dev/null
echo "OK"
printf '  -> cluster-requests-skill ... '
cluster_requests_skill_manifest | ssh "$KUBECTL_HOST" "kubectl apply --dry-run=server -f -" >/dev/null
echo "OK"

echo
echo "[3/7] Secrets (por stdin)..."
# No incluir NODERED_OPENCODE_PASSWORD en opencode-auth; va en nodered-agent-auth.
awk '!/^(NODERED_OPENCODE_PASSWORD|NODERED_ADMIN_PASSWORD)=/' "$ENV_FILE" \
  | ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic opencode-auth --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"
PROV_FILE="$BASE/info_sensible/provisioner.env"
if [[ -f "$PROV_FILE" ]]; then
  cat "$PROV_FILE" | ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic provisioner-auth --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"
else
  echo "AVISO: no hay $PROV_FILE; el pod no podrá usar el MCP de aprovisionamiento." >&2
fi
# Secret separado, no K8s API desde el pod. No imprimir NODERED_ADMIN_PASSWORD.
printf 'NODERED_ADMIN_PASSWORD=%s\n' "$NODERED_OPENCODE_PASSWORD" \
  | ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic nodered-agent-auth --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -"

echo
echo "[4/7] Skills (ConfigMaps read-only)..."
# ConfigMap keys no pueden contener '/', por eso SKILL.md + nodered-admin.mjs se montan por subPath.
nodered_admin_skill_manifest | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cluster_requests_skill_manifest | ssh "$KUBECTL_HOST" "kubectl apply -f -"

echo
echo "[5/7] Aplicando manifiestos..."
for f in $MANIFESTS; do
  printf '  -> %s\n' "$f"
  cat "$DG/$f" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
done

echo
# PROJECTS.md/opencode.jsonc/subPath/SKILL.md/nodered-admin.mjs montados con subPath:
# sin hash el servidor puede seguir usando instrucciones antiguas.
CFG_SUM="$(
  sha256sum "$DG/configmap.yaml" "$SKILL_DIR/SKILL.md" "$SKILL_DIR/scripts/nodered-admin.mjs" \
    "$SKILL_CR_DIR/SKILL.md" \
    | sha256sum | cut -d' ' -f1
)"
echo "[6/7] Rollout si cambió la configuración (sha256 $CFG_SUM)..."
ssh "$KUBECTL_HOST" "kubectl -n $NS patch deployment opencode --type=merge -p '{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"opencode.config.sha256\":\"$CFG_SUM\"}}}}}'"

echo
echo "[7/7] Esperando Deployment y certificado..."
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
echo "Node-RED nodered-admin: skill montada; Secret nodered-agent-auth; no se imprime NODERED_ADMIN_PASSWORD."
echo "PRERREQUISITO: el registro DNS de opencode.elarreglador.eu debe apuntar al ingress."
echo "PRERREQUISITO Node-RED: usuario opencode flows.read+flows.write; NetworkPolicy opencode↔nodered:1880."
echo "Tras el primer acceso, conectar OpenCode Console desde la web UI (/connect)."
