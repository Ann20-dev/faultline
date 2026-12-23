# Phase 4: GitOps with Argo CD

**Status:** complete (2026-12-23). `make kind-up` installs Argo CD and hands the
cluster to Git; everything after that is a commit.

## The loop
```
git push (code) ─▶ CI: lint, test, build, Trivy ─▶ push image sha-abc1234 to GHCR
                                                 └▶ commit "deploy(kind): sha-abc1234"
Argo CD (in the cluster) ◀── polls Git every 60 s ── deploy/envs/kind/faultline.yaml
   └▶ renders Helm, diffs against the cluster, applies, reports Healthy/Degraded
```

## Concepts
| Concept | One-liner |
|---|---|
| GitOps | Desired state lives in Git; an agent in the cluster pulls and converges to it |
| Pull vs push deploy | Pull: no cluster credentials in CI, drift is detected. Push: CI runs `helm upgrade` |
| Application | Argo CD object: "this path/chart at this revision → this namespace" |
| App-of-apps | One root Application whose manifests are Applications |
| Sync wave | Order of apply (`-2` CRDs/operators first, `1` the app last) |
| selfHeal | Live state differs from Git → Argo reverts it |
| prune | Resource removed from Git → removed from the cluster |
| AppProject | Least privilege for the deployer: allowed repos, namespaces, cluster kinds |
| Promotion by commit | A deploy is a commit, a rollback is `git revert`: auditable history for free |

## Things that actually happened
- **Self-heal:** `kubectl scale deploy/payments-api --replicas=5` was back to 2 in ~5 s.
- **Rollback drill:** pushed `tag: sha-0000bad`. Every new pod hit
  `ImagePullBackOff`, **every old pod kept serving** (`maxUnavailable: 0`). `git
  revert` + push → all Healthy in ~100 s. Zero downtime from a bad deploy.
- **The drill found a real bug.** Afterwards `make kind-demo` said CORE PROMISE
  BROKEN: 25 `settled_unknown_to_provider`. Diagnosis: the 25 were exactly the
  earlier batch, and provider-sim keeps state in memory, so its restart erased
  them from its statement. No money was wrong; the *reconciler* compared all
  history to a statement that only covers a period. Fix: `/settlements` states
  its period (`since`); older payments are counted as `unverifiable_by_provider`
  (a metric), not violations. Regression test added.
- CI's promote commits land on main → always `git pull --rebase` before pushing.
  Deploy-only and docs-only pushes no longer rebuild images (`paths-ignore`).

## Known limits
- Single environment (kind). Real setups promote dev → staging → prod by PR,
  with prod requiring approval.
- Argo CD polls every 60 s; a GitHub webhook would make syncs instant.
- Secrets are created by a script, not Git (Phase 7: External Secrets).

## Interview questions (with model answers)
1. **Why pull-based GitOps instead of `helm upgrade` from CI?** CI needs no
   cluster credentials (smaller blast radius if CI is compromised), drift is
   detected and reverted, and Git history is the audit log of every deploy.
2. **How do you roll back?** `git revert` the promote commit; Argo converges. You
   don't run `kubectl` against prod: the fix goes through the same reviewed path.
3. **What does selfHeal protect against, and when is it a problem?** Manual
   hotfixes and drift. During an incident someone may *need* a manual change:
   pause auto-sync for that app explicitly, then put the change in Git.
4. **Why sync waves?** A PodMonitor can't be applied before its CRD exists; the
   app can't start before its database. Waves + health checks order them.
5. **A bad image tag reached Git. Why was there no outage?** Rolling update with
   `maxUnavailable: 0`: old pods are only removed once new ones are Ready, and
   readiness never passed. The cost was a stuck rollout, not downtime.
