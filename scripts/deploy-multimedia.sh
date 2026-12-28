#!/bin/bash
# Despliegue del stack multimedia simplificado en el namespace "multimedia".
#
# Stack: aMule (eDonkey/KAD, WebUI amule.elarreglador.eu) → Jellyfin (jellyfin.elarreglador.eu).
# Cadena anterior Jellyseerr→*arr→Prowlarr→FlareSolverr retirada el 2026-08-29;
# qBittorrent retirado el 2026-12-26 (sin uso y CrashLoopBackOff preexistente).
# /data/torrents se conserva como inbox de archive-ingest (ver init-media-dirs.yaml).
# Ejecutar desde la raíz del repo.
#
# Uso:
#   AMULE_WEB_PWD=<pwd> AMULE_EC_PWD=<pwd> ./scripts/deploy-multimedia.sh
#
# Variables de entorno (valor por defecto entre paréntesis):
#   KUBECTL_HOST   (server) host con kubectl configurado contra el cluster
#   AMULE_WEB_PWD  password WebUI aMule (opcional; si se omite amule arranca sin auth)
#   AMULE_EC_PWD   password EC aMule (opcional)
#
# Nota: los puertos P2P de aMule (4662/4672/4665) expuestos por la cadena
# pública se documentan en 01-Network.md (LXC proxy devices en D1 + nginx stream en DV0).

set -euo pipefail

BASE="$(cd "$(dirname "$0")/.." && pwd)"
MM="$BASE/files/multimedia"
KUBECTL_HOST="${KUBECTL_HOST:-server}"
NS="multimedia"

echo "[1/5] Aplicando namespace y almacenamiento (media-data + jellyfin/amule + jellyfin local)..."
cat "$MM/namespace.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$MM/storage.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
# PVs locales para jellyfin-config (móvil con paracaídas)
if [ -f "$MM/storage-local-jellyfin.yaml" ]; then
  echo "  -> storage-local-jellyfin (2 PV local + PVC jellyfin-config-local)"
  cat "$MM/storage-local-jellyfin.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
  # Crear directorios hostPath en ambos workers (una vez, idempotente)
  for w in k8s-worker-1 k8s-worker-2; do
    echo "  Preparando /srv/k8s-local/jellyfin en $w..."
    ssh "$KUBECTL_HOST" "lxc exec $w -- sh -c 'mkdir -p /srv/k8s-local/jellyfin && chown 1000:1000 /srv/k8s-local/jellyfin && chmod 775 /srv/k8s-local/jellyfin' 2>&1 | head -n 5" || true
  done
  # Crear subdirectorio backup/jellyfin en media-data (NFS) para el paracaídas
  ssh "$KUBECTL_HOST" "kubectl -n $NS exec deploy/jellyfin -- mkdir -p /data/backup/jellyfin 2>&1 | head -n 5" || \
  ssh "$KUBECTL_HOST" "kubectl -n $NS run tmp-mkdir --rm -i --restart=Never --image=alpine:3.19 --overrides='{\"spec\":{\"nodeSelector\":{\"eu.elarreglador/worker\":\"true\"}}}' -- sh -c 'mkdir -p /data/backup/jellyfin && chown 1000:1000 /data/backup/jellyfin' --volume-mount=/data 2>&1 | head -n 5" || true
fi

echo "Esperando a que las PVCs queden Bound..."
ssh "$KUBECTL_HOST" "kubectl -n $NS wait --for=jsonpath='{.status.phase}'=Bound pvc --all --timeout=180s"
ssh "$KUBECTL_HOST" "kubectl -n $NS get pvc"

echo
echo "[2/5] Creando el árbol /data en la librería (Job init-media-dirs)..."
# Recrear el Job si ya existía (kubectl apply no lo recrea al cambiar el pod spec)
ssh "$KUBECTL_HOST" "kubectl -n $NS delete job init-media-dirs --ignore-not-found"
cat "$MM/init-media-dirs.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
ssh "$KUBECTL_HOST" "kubectl -n $NS wait --for=condition=complete job/init-media-dirs --timeout=180s"

echo
echo "[3/5] Configurando Secret de aMule (si se pasan AMULE_*_PWD)..."
if [ -n "${AMULE_WEB_PWD:-}" ] || [ -n "${AMULE_EC_PWD:-}" ]; then
  ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic amule-secret \
    --from-literal=WEBUI_PWD='${AMULE_WEB_PWD:-}' \
    --from-literal=EC_PASSWORD='${AMULE_EC_PWD:-}' \
    --dry-run=client -o yaml | kubectl apply -f -"
  echo "  Secret amule-secret aplicado"
else
  echo "  Sin AMULE_*_PWD -> amule arrancará sin password (cambiar luego con kubectl create secret)"
fi

echo
echo "[3/5] Garantizando API key de Jellyfin para jellyfin-auto-scan (Secret + ApiKeys)..."
if ! ssh "$KUBECTL_HOST" "kubectl -n $NS get secret jellyfin-apikey >/dev/null 2>&1"; then
  echo "  Secret jellyfin-apikey no existe -> generando..."
  TOKEN="$(openssl rand -hex 16 2>/dev/null || cat /proc/sys/kernel/random/uuid | tr -d '-' | cut -c1-32)"
  # Crear Secret sin exponer el token en logs (stdin, sin -v)
  ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic jellyfin-apikey --from-literal=token=$TOKEN --dry-run=client -o yaml | kubectl apply -f -" >/dev/null
  echo "  Secret jellyfin-apikey creado"
else
  echo "  Secret jellyfin-apikey ya existe -> reutilizando"
fi
# Asegurar entrada en jellyfin.db (idempotente, espera a que jellyfin cree la DB si es primer deploy)
echo "  Asegurando ApiKeys jellyfin-auto-scan en jellyfin.db..."
ssh "$KUBECTL_HOST" "kubectl -n $NS delete job jellyfin-ensure-apikey --ignore-not-found >/dev/null 2>&1 || true"
cat <<'EOJ' | ssh "$KUBECTL_HOST" "kubectl apply -f -"
apiVersion: batch/v1
kind: Job
metadata:
  name: jellyfin-ensure-apikey
  namespace: multimedia
  labels:
    app.kubernetes.io/part-of: multimedia
spec:
  ttlSecondsAfterFinished: 600
  template:
    metadata:
      labels:
        app.kubernetes.io/part-of: multimedia
    spec:
      restartPolicy: Never
      nodeSelector:
        eu.elarreglador/worker: "true"
      containers:
        - name: ensure
          image: alpine:3.19
          command:
            - /bin/sh
            - -c
            - |
              set -e
              apk add --no-cache sqlite >/dev/null 2>&1
              for i in $(seq 1 30); do
                if [ -f /config/data/data/jellyfin.db ]; then break; fi
                echo "  DB no lista, esperando... $i/30"
                sleep 2
              done
              if [ ! -f /config/data/data/jellyfin.db ]; then
                echo "  DB no encontrada tras 60s, omitiendo (se creará en próximo arranque)"
                exit 0
              fi
              TOKEN=$(cat /apikey/token)
              echo "  Insertando ApiKeys jellyfin-auto-scan..."
              sqlite3 /config/data/data/jellyfin.db "INSERT OR IGNORE INTO ApiKeys (DateCreated, DateLastActivity, Name, AccessToken) VALUES (datetime('now'), datetime('now'), 'jellyfin-auto-scan', '$TOKEN');"
              sqlite3 /config/data/data/jellyfin.db "SELECT Name FROM ApiKeys WHERE AccessToken='$TOKEN';" | grep -q jellyfin-auto-scan && echo "  OK ApiKeys verificado" || (echo "  FAIL ApiKeys"; exit 1)
          volumeMounts:
            - name: config
              mountPath: /config
            - name: apikey
              mountPath: /apikey
      volumes:
        - name: config
          persistentVolumeClaim:
            claimName: jellyfin-config-local
        - name: apikey
          secret:
            secretName: jellyfin-apikey
            items:
              - key: token
                path: token
EOJ
if ssh "$KUBECTL_HOST" "kubectl -n $NS wait --for=condition=complete job/jellyfin-ensure-apikey --timeout=120s" 2>/dev/null; then
  ssh "$KUBECTL_HOST" "kubectl -n $NS logs job/jellyfin-ensure-apikey" 2>&1 | grep -v "token" | head -n 20
else
  echo "  Aviso: jellyfin-ensure-apikey no completó a tiempo (jellyfin aún arrancando); se reintentará en próximo deploy"
  ssh "$KUBECTL_HOST" "kubectl -n $NS logs job/jellyfin-ensure-apikey 2>&1 | head -n 20" 2>&1 | grep -v "token" | head -n 20 || true
fi

echo
echo "[3/5] Desplegando aplicaciones (jellyfin, amule)..."
for app in jellyfin amule; do
  echo "  -> $app"
  cat "$MM/$app.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
done

echo
echo "[3/5] Configurando CronJobs de organization aMule (música y vídeo)..."
cat "$MM/amule-music-organizer.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
echo "  CronJob amule-music-organizer aplicado (*/29 * * * *, Forbid, activeDeadline 600s)"
if [ -f "$MM/cover-art.py" ]; then
  echo "  -> carátulas de música (ConfigMap del script + CronJob music-cover-art)..."
  # El script se entrega como binaryData: kubectl corre en el host remoto y allí
  # no existe el repo, así que se genera el YAML aquí y se envía por stdin.
  SCRIPT_B64="$(base64 -w0 "$MM/cover-art.py")"
  cat <<EOF | ssh "$KUBECTL_HOST" "kubectl apply -f -"
apiVersion: v1
kind: ConfigMap
metadata:
  name: music-cover-art-script
  namespace: multimedia
binaryData:
  cover-art.py: $SCRIPT_B64
EOF
  cat "$MM/music-cover-art.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
  echo "  ConfigMap music-cover-art-script + CronJob music-cover-art aplicados (10,39 * * * *)"
else
  echo "  AVISO: files/multimedia/cover-art.py no existe; se omite el Job de carátulas"
fi
cat "$MM/amule-inbox-router.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
echo "  CronJob amule-inbox-router aplicado (*/10 * * * *, Forbid, activeDeadline 600s)"
echo "  (mueve el vídeo suelto de la raíz de /data/amule/incoming a /data/media/movies"
echo "   y lo renombra a 'Título (Año).ext'; la WebUI de aMule deja las descargas en"
echo "   IncomingDir por defecto, así que este CronJob es lo que las hace visibles)"
if [ -f "$MM/archive-ingest.py" ]; then
  echo "  -> descompresión de comprimidos (ConfigMap del script + CronJob archive-ingest)..."
  SCRIPT_B64="$(base64 -w0 "$MM/archive-ingest.py")"
  cat <<EOF | ssh "$KUBECTL_HOST" "kubectl apply -f -"
apiVersion: v1
kind: ConfigMap
metadata:
  name: archive-ingest-script
  namespace: multimedia
binaryData:
  archive-ingest.py: $SCRIPT_B64
EOF
  cat "$MM/archive-ingest.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
  echo "  ConfigMap archive-ingest-script + CronJob archive-ingest aplicados (*/10 * * * *, Forbid, activeDeadline 1800s)"
else
  echo "  AVISO: files/multimedia/archive-ingest.py no existe; se omite el Job de descompresión"
fi

if [ -f "$MM/youtube-credentials.yaml" ]; then
  echo "  -> credenciales de YouTube (Secret youtube-credentials)..."
  if [ -n "${YOUTUBE_EMAIL:-}" ] && [ -n "${YOUTUBE_PASSWORD:-}" ]; then
    ssh "$KUBECTL_HOST" "kubectl -n $NS create secret generic youtube-credentials \
      --from-literal=YOUTUBE_EMAIL='${YOUTUBE_EMAIL}' \
      --from-literal=YOUTUBE_PASSWORD='${YOUTUBE_PASSWORD}' \
      --dry-run=client -o yaml | kubectl apply -f -" >/dev/null
    echo "  Secret youtube-credentials aplicado"
  else
    echo "  AVISO: YOUTUBE_EMAIL/YOUTUBE_PASSWORD no definidas; se omite el Secret"
    echo "    El CronJob de cuentos no podrá obtener comentarios de YouTube"
  fi
else
  echo "  AVISO: files/multimedia/youtube-credentials.yaml no existe"
fi

if [ -f "$MM/cuentos-para-dormir.py" ]; then
  echo "  -> cuentos para dormir (ConfigMap del script + CronJob)..."
  SCRIPT_B64="$(base64 -w0 "$MM/cuentos-para-dormir.py")"
  cat <<EOF | ssh "$KUBECTL_HOST" "kubectl apply -f -"
apiVersion: v1
kind: ConfigMap
metadata:
  name: cuentos-para-dormir-script
  namespace: multimedia
binaryData:
  cuentos-para-dormir.py: $SCRIPT_B64
EOF
  cat "$MM/cuentos-para-dormir.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
  echo "  ConfigMap cuentos-para-dormir-script + CronJob cuentos-para-dormir aplicados (0 2 * * *, Forbid)"
else
  echo "  AVISO: files/multimedia/cuentos-para-dormir.py no existe; se omite el CronJob de cuentos"
fi

echo
echo "[4/5] Aplicando NetworkPolicies, Certificados e Ingress (jellyfin/amule públicos)..."
cat "$MM/networkpolicy-multimedia.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$MM/networkpolicy-acme-http01.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$MM/certificate-jellyfin.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$MM/ingress-jellyfin.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$MM/certificate-amule.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$MM/ingress-amule.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
cat "$MM/jellyfin-auto-scan.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
echo "  CronJob jellyfin-auto-scan aplicado (0 * * * *, Forbid, activeDeadline 600s)"
if [ -f "$MM/jellyfin-backup.yaml" ]; then
  cat "$MM/jellyfin-backup.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
  echo "  CronJob jellyfin-db-backup aplicado (lunes/jueves 03:00, recortado 8M, 2 meses)"
fi

echo
echo "[5/5] Esperando a que todos los Deployments estén listos..."
ssh "$KUBECTL_HOST" "kubectl -n $NS rollout status deploy/jellyfin --timeout=300s"
ssh "$KUBECTL_HOST" "kubectl -n $NS rollout status deploy/amule --timeout=300s"

# Declarar librerías vía API. Va después del rollout porque necesita la API de Jellyfin
# en pie, y después de jellyfin-ensure-apikey (step 3) porque usa su API key.
echo
echo "[5/5] Declarando librerías en Jellyfin (POST /Library/VirtualFolders)..."
ssh "$KUBECTL_HOST" "kubectl -n $NS delete job jellyfin-init-libraries --ignore-not-found >/dev/null 2>&1 || true"
cat "$MM/jellyfin-libraries.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
if ssh "$KUBECTL_HOST" "kubectl -n $NS wait --for=condition=complete job/jellyfin-init-libraries --timeout=360s" 2>/dev/null; then
  ssh "$KUBECTL_HOST" "kubectl -n $NS logs job/jellyfin-init-libraries" 2>&1 | grep -v -i "token=" | head -n 20
else
  echo "  AVISO: jellyfin-init-libraries no completó; revisa 'kubectl -n $NS describe job jellyfin-init-libraries'"
  ssh "$KUBECTL_HOST" "kubectl -n $NS logs job/jellyfin-init-libraries" 2>&1 | grep -v -i "token=" | head -n 20 || true
fi

# Declarar librería "Cuentos para dormir" (vídeo). Va después de jellyfin-init-libraries
# porque ambos necesitan la API de Jellyfin y el Secret jellyfin-apikey.
echo
echo "[5/5] Declarando librería 'Cuentos para dormir' en Jellyfin (POST /Library/VirtualFolders)..."
ssh "$KUBECTL_HOST" "kubectl -n $NS delete job jellyfin-init-cuentos-libraries --ignore-not-found >/dev/null 2>&1 || true"
cat "$MM/jellyfin-init-cuentos-libraries.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
if ssh "$KUBECTL_HOST" "kubectl -n $NS wait --for=condition=complete job/jellyfin-init-cuentos-libraries --timeout=360s" 2>/dev/null; then
  ssh "$KUBECTL_HOST" "kubectl -n $NS logs job/jellyfin-init-cuentos-libraries" 2>&1 | grep -v -i "token=" | head -n 20
else
  echo "  AVISO: jellyfin-init-cuentos-libraries no completó; revisa 'kubectl -n $NS describe job jellyfin-init-cuentos-libraries'"
  ssh "$KUBECTL_HOST" "kubectl -n $NS logs job/jellyfin-init-cuentos-libraries" 2>&1 | grep -v -i "token=" | head -n 20 || true
fi

echo
echo "[5/5] Activando aceleración por hardware VAAPI para Jellyfin (SPEC 02)..."
# El DaemonSet vive en kube-system y publica el recurso gpu.intel.com/i915.
# El Job habla con la API de Jellyfin como administrador y escribe EncodingOptions
# en jellyfin.db; verifica contra /config/encoding.xml porque el GET
# /System/Configuration no devuelve esa sección en Jellyfin 12.
if [ -f "$MM/intel-gpu-plugin.yaml" ]; then
  cat "$MM/intel-gpu-plugin.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
  ssh "$KUBECTL_HOST" "kubectl -n kube-system rollout status ds/intel-gpu-plugin --timeout=180s" || \
    echo "  AVISO: el device plugin no está listo (¿faltan los devices LXD? lanza scripts/jellyfin-gpu-passthrough.sh)"
fi
if [ -f "$MM/jellyfin-vaapi.yaml" ]; then
  ssh "$KUBECTL_HOST" "kubectl -n multimedia delete job jellyfin-vaapi --ignore-not-found >/dev/null 2>&1 || true"
  cat "$MM/jellyfin-vaapi.yaml" | ssh "$KUBECTL_HOST" "kubectl apply -f -"
  if ssh "$KUBECTL_HOST" "kubectl -n multimedia wait --for=condition=complete job/jellyfin-vaapi --timeout=180s" 2>/dev/null; then
    ssh "$KUBECTL_HOST" "kubectl -n multimedia logs job/jellyfin-vaapi" 2>&1 | grep -v -i token | tail -4
  else
    echo "  AVISO: jellyfin-vaapi no completó; revisa 'kubectl -n multimedia logs job/jellyfin-vaapi'"
  fi
fi
echo "  Requisito LXC (una sola vez, idempotente): ./scripts/jellyfin-gpu-passthrough.sh"
echo "  añade el device GPU a k8s-worker-1 y k8s-worker-2 y monta /sys/class/drm."

echo
echo "OK: stack multimedia simplificado desplegado en el namespace '$NS'"
echo
echo "Verificación sugerida:"
echo "  kubectl -n $NS get pods -o wide"
echo "  kubectl -n $NS get pvc"
echo "  curl -s -o /dev/null -w '%{http_code}' https://jellyfin.elarreglador.eu/  (login Jellyfin)"
echo "  curl -s -o /dev/null -w '%{http_code}' https://amule.elarreglador.eu/     (login amuleweb)"
echo "  kubectl -n $NS get certificate"
echo "  kubectl -n $NS get cronjob"
echo "  kubectl -n $NS logs job/amule-music-organizer-<ts>   # qué canciones se han movido"
echo "  kubectl -n $NS logs job/amule-inbox-router-<ts>       # qué películas se han movido"
echo "  kubectl -n $NS logs job/archive-ingest-<ts>           # comprimidos extraídos y enrutados"
echo
echo "Notas:"
echo "  - aMule: WebUI en 4711, definir incoming=/data/amule/incoming temp=/data/amule/temp"
echo "  - aMule deja las descargas TERMINADAS en la RAÍZ de incoming. El CronJob"
echo "    amule-inbox-router las mueve a /data/media/movies y las renombra a 'Título (Año)';"
echo "    jellyfin-auto-scan las indexa en el siguiente refresh horario. Latencia 1-70 min."
echo "  - Comprimidos (RAR/RAR5, ZIP, 7z, tar.*): archive-ingest (*/10) vigila"
echo "    /data/amule/incoming, /data/torrents, /data/torrents/inbox y rescata los"
echo "    que ya cayeran en /data/media/movies; descomprime en emptyDir local,"
echo "    clasifica a Películas/Series/Música, borra el original y lanza /Library/Refresh."
echo "    /data/torrents/inbox (directorio real creado por init-media-dirs) sigue"
echo "    disponible como inbox alternativo para comprimidos manuales."
echo "  - Si prefieres que aMule escriba directamente en la subcarpeta, elige 'movies'"
echo "    en el desplegable 'Carpeta de destino' de la WebUI: el router lo detecta y no"
echo "    hace nada (followlinks=False), pero no lo hagas: basta con el valor por defecto."
echo "  - IPs liberadas: .54 (amule), .55 (amule-p2p), .56/.57, .58/.59 (antes qBittorrent)"
echo "Los detalles viven en 03-Aplicaciones.md."