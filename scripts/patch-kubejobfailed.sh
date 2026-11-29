#!/bin/bash
# Parchea la regla KubeJobFailed del PrometheusRule gestionado por el chart.
# Fuente de verdad: files/monitoring/kubejobfailed-rule.yaml -> expr de
# kube-prometheus-stack-kubernetes-apps (groups[0].rules[13]).
# Idempotente, sin escribir claves en disco, via ssh "$KUBECTL_HOST"
# Uso: ./scripts/patch-kubejobfailed.sh
# Nota: un `helm upgrade` del chart restaura la expr original; volver a ejecutar.

set -euo pipefail

BASE="$(cd "$(dirname "$0")/.." && pwd)"
CFG="$BASE/files/monitoring/kubejobfailed-rule.yaml"
KUBECTL_HOST="${KUBECTL_HOST:-server}"
NS="monitoring"
RULE="kube-prometheus-stack-kubernetes-apps"
PATH_EXPR="/spec/groups/0/rules/13/expr"

if [[ ! -f "$CFG" ]]; then
  echo "ERROR: no existe $CFG" >&2
  exit 1
fi

EXPR="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["expr"])' "$CFG")"
if [[ -z "$EXPR" ]]; then
  echo "ERROR: no se pudo extraer expr de $CFG" >&2
  exit 1
fi
echo "Expr deseada: $EXPR"

# Guardarraíl: no parchear si el índice ya no corresponde a KubeJobFailed.
CURRENT="$(ssh "$KUBECTL_HOST" "kubectl -n $NS get prometheusrule $RULE -o jsonpath='{.spec.groups[0].rules[13].alert}'")"
if [[ "$CURRENT" != "KubeJobFailed" ]]; then
  echo "ERROR: rules[13] es '$CURRENT', no KubeJobFailed; revisar el índice antes de parchear" >&2
  exit 1
fi

PATCH="$(python3 -c 'import json,sys; print(json.dumps([{"op":"replace","path":sys.argv[1],"value":sys.argv[2]}]))' "$PATH_EXPR" "$EXPR")"
echo "Parcheando $RULE en $NS..."
ssh "$KUBECTL_HOST" "kubectl -n $NS patch prometheusrule $RULE --type=json -p='$PATCH' --dry-run=server"
ssh "$KUBECTL_HOST" "kubectl -n $NS patch prometheusrule $RULE --type=json -p='$PATCH'"

echo
echo "OK: regla KubeJobFailed acotada a fallos de la última hora."
echo "Verificación:"
echo "  ssh $KUBECTL_HOST \"kubectl -n $NS get prometheusrule $RULE -o jsonpath='{.spec.groups[0].rules[13].expr}'\""
echo "  # El operador recarga la regla en ~30 s; comprobar /api/v1/rules?type=alert en Prometheus."
