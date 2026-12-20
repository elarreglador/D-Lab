---
name: android-phone
description: Gestiona el teléfono Android del laboratorio por adb (pantalla, entrada táctil, apps, logs, ficheros, Termux) cuando se pida probar, automatizar o inspeccionar el teléfono.
---

# Teléfono Android del laboratorio (adb)

## Cuándo usarla

Cuando la tarea toque el teléfono Android dedicado: probar una app, leer
notificaciones o SMS, automatizar la UI, capturar pantalla, revisar logs,
instalar un APK o ejecutar algo con Termux.

## Conexión

- El cliente `adb` está en el PATH y `ADB_SERVER_SOCKET=tcp:192.168.1.32:5037`
  ya está exportada: el servidor adb corre en el LXC `k8s-worker-2`, junto al
  USB del teléfono. No arranque un servidor propio; el remoto ya existe.
- Compruebe siempre antes de actuar:

```sh
adb devices -l
# 969991129807  device usb:1-1 product:pine_eea model:Redmi_7A device:pine
```

- Si aparece `unauthorized`, hay un diálogo de depuración USB pendiente en la
  pantalla del teléfono que hay que aceptar a mano: pida al Señor que lo haga.
- Si aparece `offline`: `adb reconnect offline`.

## Reglas de seguridad

- **Sin root**: `uid=2000(shell)`; no hay `su`. No intente elevar privilegios.
- Es infraestructura compartida (el pod y G9 usan el mismo servidor adb):
  evite operaciones que cambien de estado si no son parte de la tarea.
- Pida confirmación explícita antes de: reiniciar el teléfono
  (`adb reboot`), desinstalar o deshabilitar paquetes, borrar datos
  (`pm clear`, `rm`) o cambiar ajustes (`settings put`).
- Los SMS y las notificaciones pueden contener códigos 2FA: no los vuelque al
  chat salvo que la tarea lo pida; trate el contenido como sensible.
- No suba al teléfono APKs ni ficheros de procedencia dudosa.

## Recetas habituales

### Shell y sistema

```sh
adb shell id
adb shell getprop ro.build.version.release   # Android 10
adb shell dumpsys battery                    # nivel y temperatura
adb shell wm size                           # resolución
adb shell ip -4 addr show wlan0              # 192.168.1.15
```

### Apps

```sh
adb shell pm list packages | grep -i termux
adb shell dumpsys package com.termux | head -40
adb shell am start -n com.termux/.HomeActivity
adb shell am force-stop com.termux
```

### Pantalla e imágenes

```sh
adb exec-out screencap -p > /tmp/screen.png  # use exec-out: shell -p corrompe el PNG
adb shell screenrecord --time-limit 10 /sdcard/demo.mp4
adb pull /sdcard/demo.mp4 /tmp/
```

### Entrada (automatización de UI)

```sh
adb shell input tap 540 1200            # coordenadas en píxeles
adb shell input text 'hola%s mundo'     # los espacios se escriben como %s
adb shell input keyevent KEYCODE_HOME   # 3=HOME, 4=BACK, 26=encendido
adb shell input swipe 540 1600 540 400 300
```

### Volcado de la UI (mejor que adivinar coordenadas)

```sh
adb shell uiautomator dump /sdcard/ui.xml && adb pull /sdcard/ui.xml /tmp/ui.xml
# Busque el nodo en /tmp/ui.xml y use su bounds="[x1,y1][x2,y2]" con input tap.
```

### Logs

```sh
adb logcat -d -t 200 | tail -50
adb logcat -d -s flutter:V AndroidRuntime:E
```

### Ficheros

```sh
adb push /tmp/app.apk /sdcard/Download/
adb pull /sdcard/Download/resultado.json /tmp/
```

### Termux (shell Linux dentro del teléfono)

```sh
adb shell run-as com.termux /data/data/com.termux/files/usr/bin/bash -lc 'uname -a'
```

### Flutter / pruebas de app

```sh
# Que la app alcance un servicio que corre en el pod:
adb reverse tcp:8080 tcp:8080        # la app usa http://127.0.0.1:8080
flutter run -d 969991129807         # SDK de Flutter del pod
```

## Limitaciones conocidas

- **MIUI bloquea `adb install`** (`INSTALL_FAILED_USER_RESTRICTED`) aunque
  «Instalar vía USB» esté activado. Vía que funciona: `adb push` del APK a
  `/sdcard/Download`, abrir el gestor de archivos del teléfono y autorizar la
  fuente. Pida al Señor que complete el diálogo en pantalla.
- Sin `su`, algunas rutas del sistema no son legibles.
- El servidor adb vive en el LXC: desde el pod **no** se puede reiniciar. Si
  `adb devices` no lista nada, pida al Señor:
  `ssh D2 "sudo lxc exec k8s-worker-2 -- systemctl restart adb-server"`.

## Recuperación

1. `adb devices -l` → ¿`device`? Continúe.
2. `unauthorized` → desbloquee el teléfono y acepte «Siempre permitir».
3. `offline` → `adb reconnect offline`.
4. Lista vacía → el USB o el servidor adb están caídos y desde el pod no hay
   arreglo: pida al Señor que revise el cable, `phone-usb-sync.timer` y
   `adb-server` en D2.
