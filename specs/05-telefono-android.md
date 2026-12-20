# SPEC 05 — Teléfono Android como recurso permanente

Fecha: 2026-12-18
Estado: operativo (`verificado 2026-12-18`)

## Resumen

Teléfono Android dedicado, integrado en el clúster D-Lab para pruebas de apps
Flutter/Android, lectura de SMS/notificaciones, automatización de UI y tareas
propias con Termux. Sin root.

## Hardware y sistema

| Dato | Valor |
|---|---|
| Modelo | Xiaomi Redmi 7A (`pine_eea`) |
| Android | 10, MIUI 12, SDK 29 |
| Root | No; shell `uid=2000(shell)` |
| Cuenta Google | Propia del laboratorio |
| SIM | Propia, con número propio (operador Orange) |
| Almacenamiento | 23 G en `/data` (≈2,5 G usados tras el debloat) |
| Batería | Cargando permanentemente al 100 %; ~28 °C |

## Red

- **IP estática configurada en el teléfono**: `192.168.1.15/24`,
  puerta de enlace `192.168.1.1`, DNS1 `192.168.1.61` (AdGuard),
  DNS2 `8.8.4.4`.
- La configuración estática de Android es **por red guardada**: si el teléfono
  se conecta a otra Wi-Fi usa DHCP; tras un reset de fábrica hay que repetirla.
- El router entrega DHCP en el rango alto, así que `.15` no colisiona.
- `192.168.1.15` está reservada en el esquema de la LAN (D3 `.13`, D4 `.14`).

## Acceso adb

```
USB del teléfono → D2 → LXC k8s-worker-2 → adb-server 192.168.1.32:5037
```

- `adb-server.service` dentro del LXC escucha en `5037` con `HOME=/root`
  (clave estable en `/root/.android/adbkey`).
- Cortafuegos del servicio: acepta `127.0.0.1`, `10.244.0.0/16` (pods),
  `192.168.1.31`, `192.168.1.32` (nodos), `192.168.1.102` (G9) y `10.8.0.100`
  (G9 por WireGuard); el resto se descarta.
- `phone-usb-sync.timer` en D2 (cada 20 s) reengancha el nodo USB del LXC si
  LXD no lo actualiza tras reconectar el cable.
- **Pod**: `ADB_SERVER_SOCKET=tcp:192.168.1.32:5037` en
  `files/opencode/deployment.yaml`; así cualquier `adb` funciona aunque el
  PATH anteponga el SDK de Flutter. El initContainer enlaza el `adb` de
  platform-tools en `.local/tools/bin/adb` (`verificado 2026-12-20`: un paquete
  instalado a mano se perdió al reconstruirse el prefijo el 2026-12-18).
- **Skill `android-phone`**: recetas de gestión del teléfono desde el pod
  (`files/opencode/skills/android-phone/SKILL.md`, ConfigMap montado
  read-only en `/home/opencode/.config/opencode/skills/android-phone/`).
- **G9**: `~/.bashrc` exporta la misma variable si no está definida.
- **Hallazgo macvlan**: el LXC no puede hablar con la IP de su propio host, por
  eso el servidor adb vive dentro del LXC y no en D2.

## Debloat

- Lista curada: `files/phone/debloat.tsv` (`remove`, `disable`, `keep`).
- Script: `scripts/phone-debloat.sh --status|--dry-run|--apply|--restore|--restore-all`,
  con filtro `--category`.
- Resultado: **305 → 241 paquetes** (64 desinstalados y 1 deshabilitado).
- `pm uninstall --user 0` no borra el APK del sistema; se revierte con
  `cmd package install-existing` y un reset de fábrica lo restaura todo.
- Nunca se tocan telefonía, SMS, instaladores/permisos, Play Store + GMS/GSF,
  launcher, teclado, WebView, seguridad ni energía.
- `com.miui.android.fashiongallery` no se deja desinstalar (`Failure [-1000]`)
  y queda `disable` (`disabled-user`).

## Aplicaciones y utilidades

- **Termux 0.118.3** instalado desde el APK universal de GitHub.
  Accesible por `adb shell run-as com.termux /data/data/com.termux/files/usr/bin/bash -lc '<cmd>'`
  (uid de la app `10216`, contexto `runas_app`).
- **Instalación de APK**: `adb install` falla con
  `INSTALL_FAILED_USER_RESTRICTED` aunque «Instalar vía USB» esté activado.
  Vía que funciona: APK en `/sdcard/Download`, gestor de archivos, autorizar
  «instalar aplicaciones desconocidas» para esa fuente, aceptar el aviso de
  MIUI y pulsar INSTALAR.
- **Pruebas Flutter/Android**: `adb` del SDK de Flutter, `adb install` cuando
  MIUI lo permita, `adb reverse tcp:<puerto> tcp:<puerto>` para que la app
  alcance servicios del pod.
- **SMS/notificaciones**: `content query --uri content://sms` funciona sin
  error de permisos (0 filas: aún no hay SMS). El envío no se ha probado.
- **Automatización**: `input tap/text/keyevent`, `uiautomator dump`,
  `screencap`, `screenrecord`, cámara mediante su Activity.

## Recuperación

1. `adb devices` debe mostrar `device`. Si no:
   `ssh D2 "sudo systemctl restart adb-server"` dentro del LXC
   (`lxc exec k8s-worker-2 -- systemctl restart adb-server`) y revisar
   `journalctl -t phone-usb-sync` en D2.
   Si `adb: not found`, el enlace `.local/tools/bin/adb` desapareció:
   `ln -sf /home/opencode/.toolchain/android-sdk/platform-tools/adb /home/opencode/.local/tools/bin/adb`
   (o reiniciar el pod para que el initContainer lo recree).
2. Si el teléfono pide autorización, desbloquear y aceptar «Siempre permitir».
3. Si el Wi-Fi quedó mal configurado, el adb por USB sigue funcionando:
   corregir la red desde Ajustes del teléfono.
4. Debloat: `./scripts/phone-debloat.sh --restore <paquete>` o `--restore-all`.

## Pendiente

- Crear las cuentas de Vaultwarden y activar 2FA (ver SPEC 06).
- Probar envío de SMS y lectura de un SMS real.
- Probar recuperación tras reinicio del teléfono y de D2.
- Gestión de la carga permanente al 100 % (batería).
- Prueba Flutter de extremo a extremo con una app real.
