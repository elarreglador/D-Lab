# Optimización de la monitorización (2026-12-19)

Cambios aplicados sobre el stack `kube-prometheus-stack` para reducir consumo y
estabilizar Prometheus/Grafana. No hay release de Helm en el repositorio: se
aplicaron con parches `kubectl` desde `server` (el Helm de D1 no alcanza el API
por la red macvlan del host).

## Prometheus (`monitoring.coreos.com/v1` CR `kube-prometheus-stack-prometheus`)

```yaml
spec:
  scrapeInterval: 60s        # antes 30s
  retention: 48h             # antes 6d (no hay histórico persistente: emptyDir)
  query:
    maxConcurrency: 4        # antes el default (20)
    timeout: 30s
  containers:
    - name: prometheus
      livenessProbe:  {timeoutSeconds: 10, periodSeconds: 30, failureThreshold: 6}
      readinessProbe: {timeoutSeconds: 10, periodSeconds: 30, failureThreshold: 6}
      startupProbe:   {timeoutSeconds: 10, periodSeconds: 30, failureThreshold: 40}
```

Aplicado con:

```bash
kubectl -n monitoring patch prometheus kube-prometheus-stack-prometheus \
  --type=merge --patch-file=prom-patch.yaml
```

Efecto verificado: el pod pasó de `1/2 CrashLoopBackOff` (58 reinicios, matado
por el liveness de 3 s) a `2/2 Running` con 0 reinicios.

## ServiceMonitors retirados

`kube-proxy`, `kube-scheduler`, `kube-controller-manager`, `kube-etcd`: no
exponen métricas en este cluster LXC y generaban scrapes fallidos.

```bash
kubectl -n monitoring delete servicemonitor \
  kube-prometheus-stack-kube-proxy kube-prometheus-stack-kube-scheduler \
  kube-prometheus-stack-kube-controller-manager kube-prometheus-stack-kube-etcd
```

## Grafana (Deployment `kube-prometheus-stack-grafana`)

- `GF_PLUGINS_PREINSTALL_DISABLED=true`: no carga los plugins preinstalados
  (`grafana-lokiexplore-app`, `grafana-pyroscope-app`, `zipkin`,
  `grafana-metricsdrilldown-app`). Tras el rollout, `/var/lib/grafana/plugins`
  queda vacío.
- Recursos: `grafana` requests 256Mi, limits 1Gi (antes 200Mi/512Mi; el pico
  medido era 496Mi, al borde del OOM). Sidecars `64Mi` request / `128Mi` limit
  (antes sin límites; pico ~76Mi).
- `GOMEMLIMIT` ya se deriva de `limits.memory` por `resourceFieldRef`, así que
  sube solo con el límite.
- Dashboards: se retiró la etiqueta `grafana_dashboard=1` a los 7 ConfigMaps
  sin utilidad en este cluster (controller-manager, etcd, proxy, scheduler,
  nodes-aix, nodes-darwin, k8s-resources-multicluster). Quedan 23 provisionados.

```bash
kubectl -n monitoring patch deploy kube-prometheus-stack-grafana \
  --type=strategic --patch-file=grafana-patch.yaml
```

## Endpoints de host accesibles desde cualquier nodo

Prometheus se reprogramó a `k8s-worker-2` y los targets `host-node`/`dv0-host`
quedaron `up=0` con `no route to host`: el LXC de D2 no puede alcanzar la IP de
su propio host (`192.168.1.12`) por aislamiento macvlan. Los exporters seguían
vivos (desde G9 y desde un pod de `k8s-worker-1` respondían 200).

Solución: dispositivos `proxy` de LXD con `bind=instance` en `k8s-worker-2`,
que escuchan en la IP del LXC y conectan al host:

```bash
lxc config device add k8s-worker-2 proxy-19100 proxy bind=instance \
  listen=tcp:192.168.1.32:19100 connect=tcp:192.168.1.12:19100   # relay D1
lxc config device add k8s-worker-2 proxy-19200 proxy bind=instance \
  listen=tcp:192.168.1.32:19200 connect=tcp:192.168.1.12:19200   # relay DV0
lxc config device add k8s-worker-2 proxy-19300 proxy bind=instance \
  listen=tcp:192.168.1.32:19300 connect=tcp:192.168.1.12:9100    # host D2
```

Los `Endpoints` de `host-node.yaml` y `dv0-host.yaml` apuntan ahora a
`192.168.1.32` (puertos `19100`, `19200`, `19300`). Verificado
`2026-12-19`: `up=1` en los tres y `node_cpu_seconds_total` con 32/32/8 series.

## Descartado

- Índice `bleve` de almacenamiento unificado: se mantiene. Está atado a la
  feature de dashboards unificados de Grafana 13.1.1 y desactivarlo por entorno
  no es fiable sin romper la bóveda.
- Prometheus en RAM frente a NVMe: pendiente de decisión. Hoy usa `emptyDir`;
  el histórico se pierde en cada reinicio.

## Medición

Antes: Grafana pico 7 d 496 MiB; Prometheus 390 MiB con reinicios cada pocas
horas. Después (2026-12-19): Prometheus `2/2 Running` sin reinicios; Grafana
`3/3 Running`, 185 MiB a los 2 min (a las 24 h se revisa y se ajustan los
límites a la realidad).
