# Phase 6: Canary releases with automatic rollback

**Status:** in progress (2026-12-23). Errors and latency drills done and
measured; the ledger drill is pending (the laptop ran out of memory).

## The flow
```
git push (bad change) → Argo CD syncs → Rollout creates 1 canary pod (50%)
   → AnalysisRun every 20 s, on the CANARY's metrics only (label revision=<hash>)
       canary-traffic ≥ 10 req in 90 s | error-rate ≤ 5% | p99 ≤ 300 ms | no new ledger issues
   → 2 bad readings → ABORT: canary scaled to 0, stable keeps serving
   → git revert → Git and cluster agree again
```

## Concepts
| Concept | One-liner |
|---|---|
| Progressive delivery | Expose a new version gradually; let measurements decide |
| Canary | A small share of real traffic on the new version first |
| Blue/green | Two full copies; switch all traffic at once |
| Analysis | Promotion/abort decided by queries, not by a human watching graphs |
| Background analysis | Measured continuously during the steps; any failure aborts at once |
| failureLimit | Bad readings tolerated (1 = abort on the 2nd: one could be noise) |
| Replica-ratio split | No mesh: the share of traffic = the share of pods (per CONNECTION) |
| Synthetic traffic | Fake but real-path requests, so there is always evidence |

## Measured results
| Drill | Decision | Canary start → decision | What the analysis saw | User impact |
|---|---|---|---|---|
| good version (CI) | promoted | 2 min (by design) | 21.6 canary requests, p99 24 ms, 0 errors | none |
| errors #1 | **PROMOTED (bug in the drill)** | — | 0 everywhere: canary got ~0 traffic | 30% of requests that reached the canary failed |
| errors #2 | aborted | 69 s | error rate 37.6%, 33.7% | 61 / 685 requests got 503 (8.9%), all safe to retry |
| latency | aborted | 67 s | p99 0.995 s (limit 0.3), error rate 0 | slow payments for ~67 s on half the traffic |
| ledger | pending | | | |

## Things that actually happened
- **A broken version was promoted.** The load generator reused one keep-alive
  connection; Kubernetes Services balance *connections*, so every request went
  to the old pod, the canary saw ~0, and `or vector(0)` read "no data" as
  "0 errors". Fixes: a `canary-traffic` check (no evidence, no promotion),
  synthetic traffic with a new connection per request, and a load generator
  without keep-alive (like many phones).
- **The drill crashed after pushing the bad commit** (snap kubectl can't write
  under hidden dirs, or when run under `timeout`), leaving the bad version in
  Git. Now the script reverts on ANY exit; it did so for real in drill #2.
- **Detection takes ~70 s**: the first two readings are 0 because the new
  pod's 1-minute rate window is nearly empty. Faster = shorter windows (noisier)
  or `failureLimit: 0` (one blip aborts).
- **Errors continued ~27 s after the abort** in drill #2 (pod termination +
  endpoint update). Now measured as `user_errors_after_decision_s`.
- **The laptop thrashed** (load average 49, then 97): every payment traced at
  5/s pinned Tempo's CPU, with the host's swap full (browser 1.9 GB, VS Code
  1.2 GB, apt updates 0.6 GB). Now 10% trace sampling on kind, drill load 3/s.

## Interview questions (with model answers)
1. **Why isn't a readiness probe enough to make a deploy safe?** It checks that
   the process can serve, not that it serves correctly. Errors, latency and
   wrong results all pass readiness; a canary measures them on real traffic.
2. **Your canary passed but the version was broken. How?** It had no traffic:
   keep-alive connections pinned load to old pods. "No errors" and "no data"
   look the same unless you require evidence (a minimum request count).
3. **How do you compare canary vs stable without a service mesh?** Label metrics
   by pod-template hash and query the canary's series only; traffic share
   follows the replica ratio, per connection.
4. **What does a canary NOT protect against?** Damage it causes before the
   abort (here: up to ~70 s of half the traffic), data written in a bad format,
   and bugs that only show later or at full load. Hence small steps, fast
   checks, and reconciliation after rollback.
5. **Why roll back with `git revert` and not `kubectl argo rollouts undo`?**
   Argo CD would re-apply Git anyway (selfHeal). Git must say what runs; the
   abort is the automatic safety, the revert makes it permanent and audited.
