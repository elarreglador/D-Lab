---
name: vaultwarden
description: Guarda y consulta credenciales de automatización en la bóveda Vaultwarden compartida (organización d-lab, colección automatizacion).
---

# Vaultwarden (credenciales de automatización)

## Cuándo usarla

Cuando una tarea necesite guardar una credencial nueva (contraseña, API key,
TOTP) o consultar una existente de la bóveda compartida del clúster.

## Ubicación

- Servidor: `https://vault.elarreglador.eu`
- Cuenta del agente: `VAULTWARDEN_AGENT_EMAIL` (el correo no es secreto).
- Organización `d-lab`, colección `automatizacion`.
- La bóveda personal del Señor no se toca.

## Reglas de seguridad (obligatorias)

- Nunca imprimir contraseñas, TOTP, códigos de recuperación ni la contraseña
  maestra; tampoco en logs o mensajes de error.
- No escribir secretos en ficheros del workspace, en `TODO.md` ni en la
  respuesta al usuario.
- Las contraseñas se pasan por stdin o variables de entorno, nunca como
  argumento visible en `ps` cuando se pueda evitar.
- No guardar `BW_SESSION` en disco; vive solo en el entorno del comando.

## Preparación de la sesión

```sh
VW=/home/opencode/.config/opencode/skills/vaultwarden/scripts/vaultwarden-agent.sh
export BW_SESSION="$($VW session)"
```

## Operaciones habituales

```sh
# Organización y colección
ORG=$($VW bw list organizations | jq -r '.[] | select(.name=="d-lab") | .id')
COL=$($VW bw list collections --organizationid "$ORG" | jq -r '.[] | select(.name=="automatizacion") | .id')

# Guardar un login (la contraseña llega por stdin)
PASSWORD=$(...)            # del comando que la genere; no la imprimir
ITEM=$($VW bw get template item | jq \
  --arg n "nombre-de-la-entrada" --arg u "usuario" --arg p "$PASSWORD" \
  --arg o "$ORG" --arg c "$COL" \
  '.type=1 | .name=$n | .organizationId=$o | .collectionIds=[$c]
   | .login.username=$u | .login.password=$p')
$VW bw create item "$(printf '%s' "$ITEM" | $VW bw encode)" >/dev/null && echo "guardado"

# Consultar metadatos (sin el secreto)
$VW bw get item "nombre-de-la-entrada" | jq '{name, username: .login.username, uris: .login.uris}'

# Borrar una entrada de prueba
ID=$($VW bw list items --search "nombre-de-la-entrada" | jq -r '.[0].id')
$VW bw delete item "$ID"
```

## Notas

- Si `session` falla con error de autenticación, no reintentar en bucle: la
  cuenta o la contraseña maestra están en `info_sensible/vaultwarden-agent.env`
  (fuera del pod) y el Señor debe revisarlo.
- El CLI `bw` vive en el PVC del pod; si desaparece tras recrear el PVC, hay que
  reinstalarlo.
