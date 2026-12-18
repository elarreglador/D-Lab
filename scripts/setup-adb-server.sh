#!/usr/bin/env bash
# Deja el teléfono USB accesible por TCP desde los pods:
#   - Pasa el USB del host D2 al LXC k8s-worker-2 (red macvlan: el LXC no puede
#     hablar con la IP del host, así que el servidor adb vive DENTRO del LXC).
#   - Instala adb en el LXC si falta y habilita adb-server.service escuchando
#     en 192.168.1.32:5037 (solo pod CIDR y nodos del cluster).
#   - El cliente adb del pod (PVC /home/opencode/.local/tools/bin/adb) usa
#     ADB_SERVER_SOCKET=tcp:192.168.1.32:5037; la NetworkPolicy de
#     files/opencode/networkpolicy.yaml abre ese destino.
# La primera vez hay que desbloquear el teléfono y aceptar el diálogo de
# depuración USB ("recordar siempre").
#
# Ejecutar desde la raíz del repo:  ./scripts/setup-adb-server.sh
# Requiere: sudo sin contraseña en D2 y el teléfono enchufado por USB.
set -euo pipefail

ADB_HOST="${ADB_HOST:-D2}"
LXC_NAME="${LXC_NAME:-k8s-worker-2}"
PHONE_VENDOR_ID="${PHONE_VENDOR_ID:-2717}"

ssh "$ADB_HOST" "LXC_NAME='$LXC_NAME' PHONE_VENDOR_ID='$PHONE_VENDOR_ID' bash -s" <<'REMOTE'
set -euo pipefail

# 1) Passthrough USB al LXC (idempotente).
if ! sudo lxc config device show "$LXC_NAME" | grep -q '^phone:'; then
  sudo lxc config device add "$LXC_NAME" phone usb "vendorid=$PHONE_VENDOR_ID"
fi

# 2) adb dentro del LXC.
if ! sudo lxc exec -n "$LXC_NAME" -- bash -c 'command -v adb' >/dev/null 2>&1; then
  sudo lxc exec -n "$LXC_NAME" -- bash -c 'apt-get update -qq && apt-get install -y adb'
fi

# 3) Servicio adb server con cortafuegos (solo localhost, pod CIDR y nodos).
UNIT_B64=$(base64 -w0 <<UNIT
[Unit]
Description=ADB server del telefono USB (D-Lab), TCP para pods del cluster
After=network-online.target
Wants=network-online.target

[Service]
Environment=HOME=/root
ExecStart=/usr/bin/adb -a nodaemon server
ExecStartPre=/bin/sh -c 'iptables -C INPUT -p tcp --dport 5037 -s 127.0.0.1 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 5037 -s 127.0.0.1 -j ACCEPT'
ExecStartPre=/bin/sh -c 'iptables -C INPUT -p tcp --dport 5037 -s 10.244.0.0/16 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 5037 -s 10.244.0.0/16 -j ACCEPT'
ExecStartPre=/bin/sh -c 'iptables -C INPUT -p tcp --dport 5037 -s 192.168.1.31 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 5037 -s 192.168.1.31 -j ACCEPT'
ExecStartPre=/bin/sh -c 'iptables -C INPUT -p tcp --dport 5037 -s 192.168.1.32 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 5037 -s 192.168.1.32 -j ACCEPT'
# G9 (portátil del señor): LAN y WireGuard, para usar las herramientas android de la sesión local.
ExecStartPre=/bin/sh -c 'iptables -C INPUT -p tcp --dport 5037 -s 192.168.1.102 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 5037 -s 192.168.1.102 -j ACCEPT'
ExecStartPre=/bin/sh -c 'iptables -C INPUT -p tcp --dport 5037 -s 10.8.0.100 -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport 5037 -s 10.8.0.100 -j ACCEPT'
ExecStartPre=/bin/sh -c 'iptables -C INPUT -p tcp --dport 5037 -j DROP 2>/dev/null || iptables -A INPUT -p tcp --dport 5037 -j DROP'
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
)

sudo lxc exec -n "$LXC_NAME" -- bash -c "echo $UNIT_B64 | base64 -d > /etc/systemd/system/adb-server.service; systemctl daemon-reload; systemctl enable adb-server.service; systemctl restart adb-server.service; sleep 1; systemctl --no-pager --lines=0 status adb-server.service | head -3; adb devices -l"

# 4) Vigilante: al reenchufar el cable el numero de dispositivo USB cambia y
#    LXD no siempre refresca el nodo dentro del LXC (nodo obsoleto -> adb deja
#    de ver el telefono). El timer comprueba cada 20 s que el nodo actual del
#    host existe dentro del LXC y, si no, reengancha el dispositivo.
WATCH_B64=$(base64 -w0 <<WATCH
#!/bin/bash
# Mantiene sincronizado el nodo USB del telefono con el LXC. Lo instala
# scripts/setup-adb-server.sh del repo D-Lab.
set -u
LXC="$LXC_NAME"
PHONE="$PHONE_VENDOR_ID"

for d in /sys/bus/usb/devices/*; do
  [ -f "\$d/idVendor" ] || continue
  [ "\$(cat \$d/idVendor)" = "\$PHONE" ] || continue
  bus=\$(printf '%03d' "\$(cat \$d/busnum)")
  dev=\$(printf '%03d' "\$(cat \$d/devnum)")
  node=/dev/bus/usb/\$bus/\$dev

  if lxc exec -n "\$LXC" -- test -c "\$node" 2>/dev/null; then
    exit 0
  fi

  logger -t phone-usb-sync "nodo \$node ausente en \$LXC; reenganchando USB"
  lxc config device remove "\$LXC" phone >/dev/null 2>&1 || true
  lxc config device add "\$LXC" phone usb vendorid="\$PHONE" >/dev/null
  sleep 1
  if lxc exec -n "\$LXC" -- test -c "\$node" 2>/dev/null; then
    lxc exec -n "\$LXC" -- systemctl restart adb-server.service
  else
    logger -t phone-usb-sync "aviso: \$node sigue ausente tras reenganchar"
  fi
  exit 0
done
exit 0
WATCH
)

echo "$WATCH_B64" | base64 -d | sudo tee /usr/local/sbin/phone-usb-sync.sh >/dev/null
sudo chmod 755 /usr/local/sbin/phone-usb-sync.sh

sudo tee /etc/systemd/system/phone-usb-sync.service >/dev/null <<'SVC'
[Unit]
Description=Sincroniza el nodo USB del telefono con el LXC

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/phone-usb-sync.sh
SVC

sudo tee /etc/systemd/system/phone-usb-sync.timer >/dev/null <<'TMR'
[Unit]
Description=Vigila cada 20 s el nodo USB del telefono

[Timer]
OnBootSec=30s
OnUnitActiveSec=20s

[Install]
WantedBy=timers.target
TMR

sudo systemctl daemon-reload
sudo systemctl enable --now phone-usb-sync.timer
sudo systemctl --no-pager --lines=0 list-timers phone-usb-sync.timer | head -3
REMOTE
