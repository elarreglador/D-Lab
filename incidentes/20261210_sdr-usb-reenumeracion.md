# Informe de Incidente: pod `rtl-sdr` en CrashLoopBackOff por re-enumeración USB

**Fecha:** 2026-12-10
**Equipos Afectados:** host D1 (192.168.1.11), contenedor LXC `k8s-worker-1` (192.168.1.31), namespace `pods`, Deployment `rtl-sdr`
**Estado:** RESUELTO (blacklist DVB pendiente, ver Prevención)
**Severidad:** Baja (radio SDR inoperativa; el resto del cluster sin impacto)

---

## Descripción

El pod `rtl-sdr-7f6745865c-42cvn` llevaba 118 días de antigüedad y **623 reinicios** en `CrashLoopBackOff` (exit code 1). El contenedor moría nada más arrancar.

**Síntomas:**
- `kubectl -n pods get pods` → `rtl-sdr-... 0/1 CrashLoopBackOff 623 (3m3s ago) 118d`
- `describe pod` → `Last State: Terminated, Reason: Error, Exit Code: 1`
- Logs: `Found 1 device(s): ... Using device 0: Generic RTL2832U OEM` → **`usb_open error -4`** → `Failed to open rtlsdr device #0.`
- `lsusb` **sí** mostraba el dongle (`0bda:2838 RTL2838 DVB-T`) en el host y en el contenedor

**Impacto:** `sdr.elarreglador.eu:1234` sin servicio. El pod es de réplica única y no tiene PDB; ninguna otra aplicación depende de él.

---

## Causa Raíz

**Nodo de dispositivo USB obsoleto tras una re-enumeración del dongle.**

1. El dongle se pasa a `k8s-worker-1` con un device `usb` de LXD (`rtlsdr`, vendorid `0bda`, productid `2838`). LXD crea el nodo `/dev/bus/usb/<bus>/<dev>` dentro del contenedor al configurar el dispositivo.
2. El **2026-12-04 a las 06:48** el dongle se re-enumeró en el host D1: `USB disconnect, device number 2` → `new high-speed USB device number 3` (`189:1` → `189:2` en `/dev`).
3. LXD **no refresca** el nodo existente ante ese *hotplug*: en `k8s-worker-1` quedó `/dev/bus/usb/001/002` (`189:1`), un `major:minor` que ya no existe en el host.
4. El pod monta `/dev/bus/usb` por `hostPath` y librtlsdr abre el nodo obsoleto → `ENODEV` → libusb **`-4` (`LIBUSB_ERROR_NO_DEVICE`)**.

**Factor secundario:** el driver DVB del kernel (`dvb_usb_rtl28xxu`) está enganchado al dongle en D1 desde el arranque del 2026-10-14, porque el endurecimiento con blacklist que documenta `01-Network.md` **nunca se aplicó**. No era el bloqueo actual: librtlsdr desengancha el driver en runtime (el log muestra `Detached kernel driver` tras el arreglo), pero conviene blacklistearlo.

---

## Evidencia (verificado 2026-12-10)

```
# Host D1: el dongle real es el 003 (189:2)
ls -la /dev/bus/usb/001/
crw-rw-r-- 1 root root    189, 0 Nov  8 11:11 001
crw-rw---- 1 root plugdev 189, 2 Dec  4 06:48 003

# En k8s-worker-1: nodo obsoleto, el 189:1 ya no existe en el host
lxc exec k8s-worker-1 -- ls -la /dev/bus/usb/001/
crw-rw---- 1 root root 189, 1 Dec  4 06:27 002      ← STALE

# Kernel D1: re-enumeración del dongle el 2026-12-04
journalctl -k | grep 'usb 1-1'
dic 04 06:48:00 D1 kernel: usb 1-1: USB disconnect, device number 2
dic 04 06:48:00 D1 kernel: usb 1-1: new high-speed USB device number 3 using xhci_hcd
dic 04 06:48:00 D1 kernel: usb 1-1: dvb_usb_v2: 'Realtek RTL2832U reference design' successfully initialized and connected

# Driver DVB enganchado al dongle
ls -l /sys/bus/usb/drivers/dvb_usb_rtl28xxu/
lrwxrwxrwx ... 1-1:1.0 -> .../usb1/1-1/1-1:1.0
```

---

## Solución Aplicada

1. **Quiescer el pod** para que dejara de reiniciar durante la reparación:
   ```bash
   kubectl -n pods scale deploy/rtl-sdr --replicas=0
   ```

2. **Recrear el device USB de LXD** sin reiniciar el worker (evita tumbar el resto de pods de `k8s-worker-1`):
   ```bash
   # En D1 (usuario en el grupo lxd, sin sudo)
   lxc config device remove k8s-worker-1 rtlsdr
   lxc config device add k8s-worker-1 rtlsdr usb vendorid=0bda productid=2838
   ```

3. **Verificar el nodo dentro del contenedor** (ahora el correcto y sin el muerto):
   ```bash
   lxc exec k8s-worker-1 -- ls -la /dev/bus/usb/001/
   → crw-rw---- 1 root root 189, 2 Dec 10 18:25 003
   ```

4. **Levantar el pod:**
   ```bash
   kubectl -n pods scale deploy/rtl-sdr --replicas=1
   ```

---

## Verificación (verificado 2026-12-10)

- Pod `rtl-sdr-7f6745865c-wtpvb` → **`1/1 Running`, 0 reinicios**.
- Logs:
  ```
  Using device 0: Generic RTL2832U OEM
  Detached kernel driver
  Found Rafael Micro R820T tuner
  Tuned to 100000000 Hz.
  listening...
  ```
- Cabecera DongleInfo de 12 bytes (magic `RTL0`) recibida en toda la cadena, **en secuencia** (rtl_tcp admite un solo cliente):
  - LoadBalancer desde D2: `timeout 4 bash -c 'head -c 12 </dev/tcp/192.168.1.60/1234' | od -c` → `R T L 0 \0 \0 \0 005 \0 \0 \0 035`
  - Proxy LXC/WG desde DV0: `/dev/tcp/10.8.0.11/1234` → idem
  - Extremo público desde DV0: `/dev/tcp/sdr.elarreglador.eu/1234` → idem

---

## Lecciones Aprendidas

1. **Un `lsusb` correcto no significa que el pod pueda abrir el dispositivo.** `lsusb` enumera por sysfs; la apertura real usa el nodo `/dev/bus/usb/...`, que puede estar obsoleto. Hay que comparar `major:minor` del contenedor con el host.
2. **El passthrough USB de LXD se resuelve al configurar el device, no en cada hotplug.** Un desenchufe/re-enchufe o un reset USB cambia el número de dispositivo y deja el nodo muerto hasta re-añadir el device.
3. **El código de error de libusb es el diagnóstico:** `-4` es `NO_DEVICE` (nodo inexistente o sin backing), `-6` sería `BUSY` (driver del kernel reclamando la interfaz). Distinguirlos ahorra descartar causas.
4. **Un exit code 1 con CrashLoopBackOff no es OOM:** el `Last State` muestra `Reason: Error`, no `OOMKilled`/137.
5. **La documentación anticipaba dos cosas a medias:** `03-Aplicaciones.md` decía que tras desenchufar «se recupera al reenchufar» y `01-Network.md` que el device USB «aplica en caliente». Lo segundo es cierto al añadir, no al re-enumerarse el dongle.

---

## Prevención

1. **Aplicar el endurecimiento documentado en `01-Network.md`** (requiere contraseña de sudo en D1; no se pudo ejecutar en esta sesión):
   ```bash
   sudo tee /etc/modprobe.d/rtlsdr-blacklist.conf <<'EOF'
   blacklist dvb_usb_rtl28xxu
   blacklist rtl2832
   blacklist rtl2832_sdr
   EOF
   sudo modprobe -r dvb_usb_rtl28xxu rtl2832_sdr rtl2832
   ```
2. **Tras cualquier re-enumeración USB** (replug, reinicio de D1, reset del bus): recrear el device `rtlsdr` de LXD y reiniciar el pod.
3. **Valorar una alerta** de reinicios del pod `rtl-sdr` (la regla `PodRestarted` ya existe en `files/monitoring/alertas-personalizadas.yaml`; el pod lleva reiniciando desde octubre sin aviso visible en esta revisión).
4. **Alternativa de fondo:** usar un symlink estable por udev en el host en vez de depender del número de dispositivo USB. Requiere que LXD soporte pasar el nodo y un `hostPath` del symlink; no se ha evaluado.

---

## Referencias

- `01-Network.md` § Radio SDR remota (rtl_tcp) — LXC proxy device
- `03-Aplicaciones.md` § Radio SDR remota (rtl_tcp)
- `files/sdr/sdr.yaml` — Deployment `rtl-sdr`, Service `LoadBalancer 192.168.1.60`
- `incidentes/20261014_nfs-ganesha-glusterfs-race.md` — patrón similar: estado obsoleto tras reinicio
