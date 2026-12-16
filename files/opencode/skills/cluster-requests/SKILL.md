---
name: cluster-requests
description: Pide al agente local de D-Lab acciones sobre el clúster (aplicar manifiestos, borrar recursos propios, consultar estado) escribiendo ficheros de petición en /home/opencode/cluster-requests. Úsala cuando un proyecto necesite algo que solo el clúster puede hacer y no puedas resolverlo dentro del pod. El agente local revisa, el Señor confirma y el resultado se escribe en answers/.
---

# Peticiones al agente del clúster

Este pod no tiene `kubectl` ni credenciales del clúster. Cuando un proyecto necesite crear, cambiar o borrar algo en Kubernetes, se pide al agente local mediante una cola de ficheros. El agente local revisa la petición, se la muestra al Señor y solo entonces la ejecuta.

## Dónde

```
/home/opencode/cluster-requests/
  ALLOWED-NAMESPACES      # registro: namespaces que puedes gestionar
  pending/                # tus peticiones, una por fichero YAML
  answers/                # respuestas del agente local, REQ-<id>.md
```

Antes de pedir algo, lee `ALLOWED-NAMESPACES`. Hoy contiene solo `cara` (la voz `voz-api` se migró allí el 2026-12-15). Una petición sobre cualquier otro namespace se rechaza.

## Formato de una petición

Fichero `pending/REQ-<AAAAMMDD>-<NNN>.yaml`:

```yaml
id: REQ-20261215-002
namespace: cara
action: apply            # apply | delete | inspect | status
manifests: /home/opencode/proyectos/cara/deploy/overlays/cara
summary: Despliega la Cara y su voz (voz-api) en el namespace cara
reason: El bot necesita generar audio desde dentro del clúster.
risk: low
verification: rollout status del Deployment y consulta al endpoint de salud
secrets_needed: []       # solo nombres de claves, nunca valores
```

- `id`: único y coherente con el nombre del fichero.
- `namespace`: uno de `ALLOWED-NAMESPACES`.
- `action`:
  - `apply`: aplica un overlay Kustomize o un fichero YAML que ya está en el workspace.
  - `delete`: borra recursos propios (indica `resources`).
  - `inspect` o `status`: solo lectura de lo que ya existe.
- `manifests`: ruta absoluta dentro del workspace. El agente local la revisa; no se aceptan URLs ni comandos.
- `secrets_needed`: nombres de claves; los valores los aporta el Señor por separado.

## Reglas

1. Una petición = una acción. No mezcles crear, borrar y cambiar en el mismo fichero.
2. Nunca incluyas valores de secretos, tokens ni contraseñas. Si necesitas un secreto, nombra la clave y explica para qué.
3. Prohibido pedir: otro namespace, permisos de clúster, recursos privilegiados, `hostPath`, `hostNetwork`, `hostPort`, imágenes `:latest`, CRDs, o cambios en `kube-system`, `pods`, `monitoring`, `ingress-nginx`, `cert-manager` u `opencode`.
4. No escribas en `answers/` ni borres peticiones ya respondidas.
5. Antes de crear una petición nueva, busca una parecida en `pending/` y en `answers/` para no duplicar.
6. Si la respuesta es `rejected`, no insistas con lo mismo: corrige el motivo o consulta al Señor.
7. Los manifiestos que pidas aplicar deben estar versionados en tu workspace.

## Qué se puede pedir

- Crear o ajustar el namespace del proyecto, su cuota, LimitRange y ServiceAccount.
- Aplicar los manifiestos del proyecto: Deployments, StatefulSets, Services, CronJobs, NetworkPolicies, Ingress.
- Crear secretos por nombre de clave (el valor lo pone el Señor).
- Consultar estado, eventos o logs.
- Borrar recursos del propio proyecto.

## Ciclo de vida

```
pending/REQ-....yaml  ->  el agente local valida y muestra al Señor
                     ->  answers/REQ-....md  (approved | rejected | applied | failed)
```

El agente local puede tardar: no esperes la respuesta en bucle; sigue con tu trabajo y consulta `answers/` cuando el Señor te lo pida.
