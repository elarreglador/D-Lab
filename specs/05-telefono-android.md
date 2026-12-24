# SPEC 05 — Teléfono Android como recurso permanente

Fecha: 2026-12-18
Estado: operativo (`verificado 2026-12-20`)

## Resumen

Teléfono Android dedicado, integrado en el clúster D-Lab para pruebas de apps
Flutter/Android, lectura de SMS/notificaciones, automatización de UI y tareas
propias con Termux. Sin root.

## Hardware y sistema

| Dato | Valor |
|---|---|
| Modelo | Xiaomi Redmi 7A (`pine_eea`) |
| Android | 10, MIUI 12, SDK 29 |
| ABI | `armeabi-v7a` (ROM de 32 bits; los APK sin librerías nativas o con `armeabi-v7a` sirven) |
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
  `screencap`, `screenrecord`, cámara mediante su Activity. Las coordenadas de
  `input tap` coinciden con las `bounds` del dump de uiautomator aunque la
  captura de pantalla salga en otra orientación: guiarse siempre por el dump.
- **Fondo de pantalla** (`verificado 2026-12-20`): la imagen debe estar
  indexada en MediaStore (si se copió con `adb push`, forzar el escaneo con
  `am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file:///sdcard/Download/<img>`)
  y se aplica con el recortador del sistema:
  `am start -n com.android.wallpapercropper/.WallpaperCropActivity -a android.intent.action.ATTACH_DATA -d content://media/external/images/media/<id> -t image/jpeg -f 1`
  y pulsando «ESTABLECER FONDO». El flujo `ATTACH_DATA` con `file://` acaba en
  apps equivocadas (Contactos, Termux) y Galería muere al abrir la foto.
- **Lienzo del wallpaper** (`verificado 2026-12-20`): con la pantalla en
  horizontal `dumpsys wallpaper` da `mWidth=1440 mHeight=1440` (cuadrado); una
  imagen 1440x720 se estira y recorta. Solución: preparar un JPEG cuadrado con
  la banda nítida 1440x720 en el centro y relleno difuminado arriba/abajo:
  `convert img -resize 1440x1440^ -gravity center -extent 1440x1440 -blur 0x20 -modulate 60 bg.jpg`
  y `convert bg.jpg img -gravity center -composite final.jpg`.
  Para que el texto quede boca arriba en horizontal, el original vertical se
  gira `-90` (`convert original -rotate -90`).

## Launcher y orientación (2026-12-20)

- MIUI Home (`com.miui.home`) se declara en vertical
  (`mCurrentAppOrientation=SCREEN_ORIENTATION_PORTRAIT`): no gira aunque el
  teléfono esté tumbado. `wm set-fix-to-user-rotation enabled` +
  `wm set-user-rotation lock 1` lo giran a la fuerza, pero MIUI Home no tiene
  diseño horizontal: queda una franja vertical centrada con barras negras.
- **Launcher actual: Lawnchair 12.1.0-alpha.4** (`app.lawnchair`, APK de las
  releases oficiales de GitHub; `minSdk 26`, incluye `armeabi-v7a`). MIUI Home
  sigue instalado pero ya no es el inicio.
- Ajuste clave: Configuración de inicio → «Permitir rotación de la pantalla de
  inicio» (actividad `app.lawnchair/com.android.launcher3.settings.SettingsActivity`).
- Instalación: `adb install` falla por MIUI (`INSTALL_FAILED_USER_RESTRICTED`).
  Vía que funciona: Mi File Manager (`com.mi.android.globalFileexplorer`) →
  Descargas → APK → INSTALAR. Play Protect bloquea el APK al principio
  («Aplicación bloqueada»): se desactivó temporalmente la verificación con
  `settings put global package_verifier_enable 0` y se restauró a `1` al
  terminar.
- Home por defecto: `cmd package set-home-activity app.lawnchair/.LawnchairLauncher`.
- Los overrides `wm set-user-rotation`/`wm set-fix-to-user-rotation` **no
  persisten** tras reiniciar; el ajuste de Lawnchair sí.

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
