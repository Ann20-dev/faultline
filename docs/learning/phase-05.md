# Phase 5: Observability, SLOs and burn-rate alerts

**Status:** complete (2026-12-23). `make mon-up` → Grafana http://127.0.0.1:3000
(dashboard *FaultLine — core promise & SLOs*); `make rules-test` unit-tests the alerts.

## What runs where
```
kind:  apps ──OTLP traces──▶ otel-collector (DaemonSet, ~100 MB)
                              ├─ scrapes /metrics (apps + CNPG) ─remote write─┐
                              ├─ tails /var/log/pods ───────────────OTLP──────┤
                              └─ forwards traces ───────────────────OTLP──────┤
host (docker compose):  Prometheus ◀───────┬──────────────────────────────────┘
   Alertmanager ◀─ alerts ─┘    Loki   Tempo    Grafana (reads all three)
```
Why the split: see [ADR 0008](../adr/0008-observability-backends-outside-kind.md).

## Concepts
| Concept | One-liner |
|---|---|
| Metrics / logs / traces | How much and how fast / what happened, in words / where the time went for ONE request |
| RED | Rate, Errors, Duration: the three numbers for any request-driven service |
| Cardinality | Every label value = a new series; label by route template, never by payment id |
| SLI / SLO | Indicator (good/total) / target for it over 30 days (99.5%) |
| Error budget | 1 − SLO: the failures you are *allowed* (0.5% ≈ 3.6 h of 30 d) |
| Burn rate | How fast you spend it: 1 = exactly on budget, 14.4 = a month's budget in ~2 days |
| Multi-window alert | Long window (1h) proves it's real; short window (5m) proves it's still happening |
| Zero-tolerance invariant | No budget for losing money: one violation pages |
| Trace context propagation | `traceparent` carried through the outbox row and NATS headers |
| Sampling | Deciding which traces to keep; we drop traces that *start* with a DB/HTTP client call |

## The SLOs
| SLO | Objective | Bad event |
|---|---|---|
| availability | 99.5% | POST /payments → 5xx |
| latency | 99% | POST /payments > 300 ms |
| completion | 99% | accepted → final > 30 s |
| core promise | **100%** | any reconciler issue, ledger ≠ 0, reconciler stale > 60 s |

Alerts: page at 14.4× (1h & 5m) or 6× (6h & 30m); ticket at 3× (1d & 2h) or 1× (3d & 6h).

## Things that actually happened
- **I OOM-killed the cluster.** kube-prometheus-stack's CRDs pushed the API server
  to 1.2 GB; 15 OOM kills, host at 174 MB free. The node container now has a hard
  memory cap, so an overshoot kills pods, not your editor. Lesson: operators cost
  API-server memory, not only their own pods.
- **Alert tests caught nothing wrong, and that's the point:** `make rules-test`
  shows the page fires at 10% errors, stays quiet at 0.1%, and **stops** 10 min
  after the fix (the 5m window), all before any real incident.
- **Trace noise:** relays poll several times a second; each SELECT was a
  one-span trace burying real ones. A sampler now drops traces that start with a
  CLIENT span.
- **One payment = one trace:** 57 spans, 6 services, 1.35 s: API → relay → NATS
  → ledger → NATS → processor → provider → callback → relay → ledger. The trace
  shows ~300 ms gaps at each relay hop = the outbox poll interval: **the relay,
  not the DB or provider, dominates end-to-end latency.**
- Logs carry `trace_id`, so Grafana links a log line to its trace and back.

## Known limits
- Backends are single-process with local disk: fine for a laptop. On AWS: S3 for
  Loki/Tempo, or managed (Amazon Managed Prometheus, CloudWatch, X-Ray).
- Alertmanager routes nowhere (`null`); production routes page → on-call, ticket → queue.
- No container CPU/memory metrics (cAdvisor) locally; kube-state-metrics skipped.
- uvicorn-served apps' access logs don't carry trace_id yet (workers do).

## Interview questions (with model answers)
1. **Why burn-rate alerts instead of "error rate > 1%"?** A threshold either
   pages on harmless blips or misses slow leaks. Burn rate ties the alert to the
   SLO: page only when the budget would be gone soon; ticket for slow burns.
2. **Why two windows per alert?** The long window prevents paging on a short
   spike; the short window makes the alert resolve minutes after the fix instead
   of an hour later.
3. **The core promise has no error budget. Why?** Losing or double-paying money
   isn't a degraded experience, it's a correctness failure. Budgets are for
   things users tolerate occasionally; this they don't.
4. **How does a trace survive a message queue?** The producer injects the W3C
   `traceparent` into the message (here: stored in the outbox row, then sent as a
   NATS header); the consumer extracts it and starts its span as a child.
5. **What's cardinality and how did you control it?** Each unique label set is a
   time series in memory. Routes are labelled by template (`/payments/{id}`),
   probes are excluded, cAdvisor metrics are filtered to the few we graph.
