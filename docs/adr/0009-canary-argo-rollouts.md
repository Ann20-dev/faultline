# 0009. Canary releases with Argo Rollouts and Prometheus analysis

- **Status:** accepted
- **Date:** 2026-12-23

## Context
A rolling update replaces every pod as soon as the new version passes its
readiness probe. Readiness proves "it's up", not "it's correct": a version
that fails 30% of payments, is 3x slower, or books wrong amounts in the ledger
would be rolled out to everyone.

## Decision
- payments-api is an Argo Rollouts `Rollout` (the same pod template as the
  Deployment, plus a canary strategy). Steps: 50% (1 of 2 pods) → observe 2m →
  100%. Without a service mesh, traffic follows the replica ratio.
- **Background analysis** (AnalysisTemplate, Prometheus) on the canary's pods
  only, using the Rollouts revision hash the collector adds as a label:
  `canary-traffic` (enough evidence), `error-rate` (≤ 5% 5xx), `p99-latency`
  (≤ 300 ms, the SLO), `ledger-mismatch` (no NEW reconciler issues, ledger
  sums to 0). Two bad readings → abort → canary scaled to 0.
- **Synthetic traffic** (busybox, a payment probe every 2 s from an unfunded
  wallet) so a canary always has evidence.
- `make bad-deploy FAULT=errors|latency|ledger` ships a fault **through Git**
  under steady load, measures the decision, and rolls back with `git revert`.

## Alternatives considered
- **Blue/green**: instant switch and rollback, but 2x pods and everyone moves at once.
- **Mesh traffic splitting (Istio, Linkerd) / ingress-based weights**: exact
  percentages and per-request routing; too heavy for the laptop. On EKS, the
  ALB or a Gateway API controller can do weighted routing.
- **Flagger**: similar to Rollouts; Rollouts integrates with the Argo CD in use.

## Consequences
- Proven (see docs/learning/phase-06.md): errors and latency faults are aborted
  ~70 s after the canary starts; a good version is promoted with real evidence.
- **Lesson from drill 1:** a version failing 30% of payments was PROMOTED. HTTP
  keep-alive pinned all load to the old pods (Services balance connections),
  the canary saw ~0 requests, and every check read "0 errors". Fixed with the
  `canary-traffic` check (no evidence, no promotion) and synthetic traffic.
- The core-promise check can't tell which version handled a payment: it watches
  for NEW issues. Damage done by a canary persists after rollback and needs
  repair (correcting entries), which is a separate, deliberate step.
- Every deploy takes ≥ 2.5 min. The chaos hook (`PAYMENTS_INJECT_FAULT`) exists
  in production code; Phase 9 adds a Kyverno policy rejecting it outside kind.
