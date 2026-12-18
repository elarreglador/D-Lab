#!/usr/bin/env bash
# Debloat reversible del teléfono Android del clúster (Redmi 7A, sin root).
#
# Lee la lista curada files/phone/debloat.tsv y aplica:
#   remove  -> adb shell pm uninstall --user 0 <paquete>
#   restore -> adb shell cmd package install-existing <paquete>
# Nunca borra el APK del sistema: un reset de fábrica lo restaura todo.
#
# Uso (desde la raíz del repo):
#   ./scripts/phone-debloat.sh --status
#   ./scripts/phone-debloat.sh --dry-run [--category ads]
#   ./scripts/phone-debloat.sh --apply   [--category ads]
#   ./scripts/phone-debloat.sh --restore com.miui.msa.global
#   ./scripts/phone-debloat.sh --restore-all
#
# Variables:
#   ADB                  binario adb (adb)
#   ADB_SERVER_SOCKET    por defecto tcp:192.168.1.32:5037 (servidor del LXC)
#   PHONE_DEBLOAT_LIST   lista alternativa (files/phone/debloat.tsv)
#
# Requiere exactamente un dispositivo conectado, salvo que se fije ANDROID_SERIAL.
set -euo pipefail

BASE="$(cd "$(dirname "$0")/.." && pwd)"
LIST="${PHONE_DEBLOAT_LIST:-$BASE/files/phone/debloat.tsv}"
ADB="${ADB:-adb}"
export ADB_SERVER_SOCKET="${ADB_SERVER_SOCKET:-tcp:192.168.1.32:5037}"

MODE="dry-run"
CATEGORY=""
RESTORE_PKG=""

die() { echo "ERROR: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --status) MODE="status" ;;
    --dry-run) MODE="dry-run" ;;
    --apply) MODE="apply" ;;
    --restore-all) MODE="restore-all" ;;
    --restore) MODE="restore"; RESTORE_PKG="${2:?falta el paquete}"; shift ;;
    --category) CATEGORY="${2:?falta la categoría}"; shift ;;
    -h|--help) sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "opción desconocida: $1" ;;
  esac
  shift
done

[[ -f "$LIST" ]] || die "no existe la lista $LIST"
command -v "$ADB" >/dev/null 2>&1 || die "no encuentro adb ($ADB)"

require_device() {
  local serial="${ANDROID_SERIAL:-}"
  local count state
  count="$("$ADB" devices | awk 'NR>1 && $2=="device"' | wc -l)"
  if [[ -n "$serial" ]]; then
    state="$("$ADB" -s "$serial" get-state 2>/dev/null | tr -d '\r' || true)"
    [[ "$state" == "device" ]] || die "el dispositivo $serial no está en estado device"
    return
  fi
  [[ "$count" -eq 1 ]] || die "esperaba 1 dispositivo adb en estado device, hay $count (use ANDROID_SERIAL)"
}

installed_packages() {
  "$ADB" shell pm list packages --user 0 | sed 's/^package://' | tr -d '\r' | sort
}

disabled_packages() {
  "$ADB" shell pm list packages -d --user 0 | sed 's/^package://' | tr -d '\r' | sort
}

is_installed() { grep -Fxq "$1" <<<"$INSTALLED"; }
is_disabled() { grep -Fxq "$1" <<<"$DISABLED"; }

row_valid() {
  [[ "$1" =~ ^[A-Za-z0-9._]+$ ]] || die "nombre de paquete inválido: $1"
}

require_device
INSTALLED="$(installed_packages)"
DISABLED="$(disabled_packages)"

case "$MODE" in
  status)
    printf '%-45s %-9s %s\n' "PAQUETE" "ESTADO" "CATEGORÍA"
    while IFS=$'\t' read -r -u 3 pkg action category _reason; do
      [[ -z "${pkg:-}" || "$pkg" == \#* ]] && continue
      if is_installed "$pkg"; then
        if is_disabled "$pkg"; then st=deshabilitado; else st=instalado; fi
      else st=retirado; fi
      printf '%-45s %-9s %s\n' "$pkg" "$st" "$category"
    done 3< "$LIST"
    ;;

  dry-run)
    n=0
    while IFS=$'\t' read -r -u 3 pkg action category reason; do
      [[ -z "${pkg:-}" || "$pkg" == \#* ]] && continue
      [[ "$action" == remove || "$action" == disable ]] || continue
      [[ -n "$CATEGORY" && "$category" != "$CATEGORY" ]] && continue
      row_valid "$pkg"
      if is_installed "$pkg"; then
        if is_disabled "$pkg"; then
          echo "ya deshabilitado: $pkg  [$category]"
        elif [[ "$action" == disable ]]; then
          echo "deshabilitaría: $pkg  [$category]  $reason"
          n=$((n + 1))
        else
          echo "eliminaría: $pkg  [$category]  $reason"
          n=$((n + 1))
        fi
      fi
    done 3< "$LIST"
    echo "Total: $n paquetes."
    ;;

  apply)
    n=0; fail=0
    while IFS=$'\t' read -r -u 3 pkg action category reason; do
      [[ -z "${pkg:-}" || "$pkg" == \#* ]] && continue
      [[ "$action" == remove || "$action" == disable ]] || continue
      [[ -n "$CATEGORY" && "$category" != "$CATEGORY" ]] && continue
      row_valid "$pkg"
      if ! is_installed "$pkg"; then
        echo "ya retirado: $pkg"
        continue
      fi
      if [[ "$action" == disable ]] && is_disabled "$pkg"; then
        echo "ya deshabilitado: $pkg"
        continue
      fi
      if [[ "$action" == disable ]]; then
        out="$("$ADB" shell pm disable-user --user 0 "$pkg" 2>&1 | tr -d '\r' || true)"
      else
        out="$("$ADB" shell pm uninstall --user 0 "$pkg" 2>&1 | tr -d '\r' || true)"
      fi
      if [[ "$out" == Success* || "$out" == *"new state: disabled-user"* ]]; then
        echo "OK ${action}: $pkg  [$category]"
        n=$((n + 1))
      else
        echo "FALLO $pkg: $out" >&2
        fail=$((fail + 1))
      fi
    done 3< "$LIST"
    echo "Retirados: $n; fallos: $fail."
    [[ "$fail" -eq 0 ]]
    ;;

  restore)
    row_valid "$RESTORE_PKG"
    if ! grep -qE "^${RESTORE_PKG//./\\.}	" "$LIST"; then
      die "$RESTORE_PKG no está en $LIST"
    fi
    en="$("$ADB" shell pm enable --user 0 "$RESTORE_PKG" 2>&1 | tr -d '\r' || true)"
    echo "$en"
    out="$("$ADB" shell cmd package install-existing "$RESTORE_PKG" 2>&1 | tr -d '\r' || true)"
    echo "$out"
    ;;

  restore-all)
    n=0
    while IFS=$'\t' read -r -u 3 pkg action _category _reason; do
      [[ -z "${pkg:-}" || "$pkg" == \#* ]] && continue
      [[ "$action" == remove || "$action" == disable ]] || continue
      if ! is_installed "$pkg"; then
        out="$("$ADB" shell cmd package install-existing "$pkg" 2>&1 | tr -d '\r' || true)"
        echo "$pkg: $out"
        n=$((n + 1))
      elif is_disabled "$pkg"; then
        out="$("$ADB" shell pm enable --user 0 "$pkg" 2>&1 | tr -d '\r' || true)"
        echo "$pkg: $out"
        n=$((n + 1))
      fi
    done 3< "$LIST"
    echo "Restaurados: $n."
    ;;
esac
