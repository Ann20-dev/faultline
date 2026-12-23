# 0008. Observability: OpenTelemetry Collector in the cluster, backends outside

- **Status:** accepted
- **Date:** 2026-12-23

## Context
Phase 5 needs metrics, logs, traces, SLOs and alerts. The first attempt ran
kube-prometheus-stack + Loki + Tempo inside kind. On this 6.8 GiB laptop the host
apps use ~4 GB, leaving kind ~2.9 GB, of which the base platform already uses
~2.2–2.9 GB. The Prometheus Operator's ~10 large CRDs alone pushed
kube-apiserver from ~0.87 to 1.2 GB (the API server keeps every CRD's OpenAPI
schema in memory): 15 OOM kills inside the node, an unresponsive API server, and
the host down to 174 MB free. The node was stopped to protect the host.

## Decision
- **Inside the cluster: one OpenTelemetry Collector per node** (~100 MB). It
  scrapes `/metrics` of pods labelled `faultline.dev/scrape` + CNPG (Prometheus
  receiver → remote write), tails pod logs (→ Loki OTLP) and relays app traces
  (→ Tempo OTLP).
- **Backends in Docker Compose on the host** (`make mon-up`): Prometheus,
  Alertmanager, Grafana, Loki, Tempo. Receivers bind only to the kind network's
  gateway IP (reachable from kind, not the LAN); UIs bind to 127.0.0.1.
- SLO/alert rules live **in the app's Helm chart** (versioned with the code they
  measure) and are rendered for Prometheus by `make mon-rules`; on a cluster with
  the Prometheus Operator CRDs the chart emits PrometheusRule/PodMonitor instead
  (`.Capabilities` check).
- kind's node container gets a hard memory cap (`docker update --memory`), so an
  overshoot kills pods inside kind, never the host's editor.

## Alternatives considered
- **kube-prometheus-stack in kind**: the standard, but doesn't fit (above).
- **Plain Prometheus chart in kind (no operator)**: no CRDs, but Grafana + Loki +
  Tempo would still need ~450 MB the cluster doesn't have.
- **Observability only on AWS**: loses the fast local feedback loop for
  dashboards and alerts.

## Consequences
- Apps only know "send OTLP to the collector". On AWS the collector's exporters
  point at managed or in-cluster backends; apps don't change.
- The pull model becomes push (remote write): `up` is produced by the collector,
  and the job label reads `faultline/faultline`.
- The kind gateway IP is per machine (`deploy/envs/kind/otel-collector.yaml`).
- Lesson: count an operator's cost to the API server, not just its pods; measure
  `free -m` and add one component at a time.
