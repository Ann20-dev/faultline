# Phase 3: Kubernetes on kind

**Status:** complete (2026-12-23). `make kind-up` builds everything from zero;
`make netpol-test` 10/10; `make kind-demo` holds the core promise.

## What runs where
```
namespace cnpg-system     CloudNativePG operator
namespace faultline-data  pg-1 (Postgres, CNPG Cluster)  nats-0 (JetStream)  db-bootstrap Job
namespace faultline       payments-api x2  payments-relay  payments-processor x2
                          ledger-worker x2  ledger-relay  provider-sim  reconciler
kube-system               Calico (CNI + NetworkPolicy), CoreDNS, kube-proxy
```
Two charts: [faultline-data](../../deploy/helm/faultline-data) (DB cluster, users,
data-namespace policies) and [faultline](../../deploy/helm/faultline) (7
components from **one** template). Upstream charts: cnpg, nats.

## Concepts
| Concept | One-liner |
|---|---|
| Deployment / ReplicaSet / Pod | Desired state → controller keeps N identical pods running |
| Service | Stable name + IP in front of changing pods; NodePort exposes it on the node |
| startup probe | Grace period for slow boots; liveness doesn't count until it passes |
| liveness probe | "Am I hung?" → restart. **Never** depends on DB/broker (or one blip restarts everything) |
| readiness probe | "Can I do my job?" → removed from Service endpoints / rollout waits |
| requests vs limits | Requests reserve capacity for scheduling; memory limit = OOM-kill ceiling. No CPU limit (throttling hurts latency) |
| maxUnavailable: 0 | Rolling update never removes a working pod until its replacement is Ready |
| PodDisruptionBudget | Voluntary disruptions (drains, upgrades) can't take the last copy |
| securityContext | non-root, read-only root FS, no privilege escalation, drop ALL caps, seccomp |
| automountServiceAccountToken: false | Pods that don't call the K8s API don't get a token to steal |
| NetworkPolicy | Default deny in+out, then explicit allows; selectors by labels/namespaces |
| Operator (CNPG) | Software that runs software: encodes the DBA's runbook (failover, replicas) |
| Helm hook Job | Runs at a point in the release lifecycle (post-install DB bootstrap) |

## Things that actually happened
1. **The incident, replayed.** Shipping the Phase 1 bug (relay → NATS :4223)
   as a rollout: new pod `0/1` (readiness fails: `nats_connected=false`), old
   pod keeps publishing, rollout stalls instead of completing.
   `kubectl rollout undo` restores it. *Probes + maxUnavailable 0 turned an
   outage into a stuck deploy.*
2. **The CNI didn't enforce what the policy said.** On kindnet a pod under
   "deny all egress" couldn't do DNS but *could* open TCP to another pod by IP.
   Switched to Calico (ADR 0005); `make netpol-test` now proves 10 paths.
   *Lesson: test security controls; a policy object is not enforcement.*
3. **`kind load` failed** with Docker 29's containerd image store
   (`content digest not found`). The cluster pulls the CI-built images from
   GHCR instead, which is closer to production anyway.

## Known limits (say these before the interviewer does)
- Policies trust **labels**: anyone allowed to create pods in `faultline` could
  add `faultline.dev/postgres-client=true`. Mitigations: RBAC on pod creation,
  Kyverno rules on labels (Phase 9), or identity-aware policies (Cilium/mesh).
- Data-namespace **egress** is open (CNPG must reach the API server).
- Single node: PDBs and spreading are demonstrated, not truly tested.
- provider-sim keeps state in memory → must stay at 1 replica.

## Interview questions (with model answers)
1. **Liveness vs readiness: what's the difference and what goes wrong if you
   mix them up?** Liveness restarts a hung process; readiness stops sending it
   work. If liveness checks the database, a 30 s DB blip restarts every pod at
   once (thundering herd, lost in-flight work, CrashLoopBackOff hides the real
   cause). Readiness is where dependency checks belong.
2. **How do you do a zero-downtime deploy?** Readiness probes,
   `maxUnavailable: 0` / `maxSurge: 1`, a `preStop` sleep so endpoints update
   before the process stops, graceful shutdown, and backward-compatible DB
   migrations (expand → migrate → contract).
3. **Requests vs limits?** Requests are what the scheduler reserves; limits are
   the ceiling. Memory over limit → OOMKilled. CPU limit → throttling even
   when the node is idle, so many teams set CPU requests but no CPU limit.
4. **What is a NetworkPolicy and what's a common gotcha?** A firewall for pods
   by labels/namespaces. Gotchas: it's only enforced if the CNI supports it
   (we proved kindnet didn't fully); once any policy selects a pod, everything
   not allowed is denied, including DNS, so you must allow DNS explicitly.
5. **Why run Postgres with an operator instead of a StatefulSet?** A
   StatefulSet gives stable storage and names, but not failover, replication,
   backups or safe switchover. An operator encodes those runbooks; CNPG
   promotes a standby and repoints the `-rw` Service automatically.
