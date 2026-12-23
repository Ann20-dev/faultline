# 0007. GitOps with Argo CD (app-of-apps, CI promotes by commit)

- **Status:** accepted
- **Date:** 2026-12-23

## Context
After Phase 3 the cluster was changed by whoever ran `helm upgrade` last. Nothing
recorded what *should* be running, manual fixes drifted silently, and rollback
meant remembering the previous command.

## Decision
Git is the single source of truth; Argo CD pulls it into the cluster.
- **App-of-apps**: one `root` Application points at `deploy/argocd/apps/`; each
  file there is one Application (cnpg, nats, faultline-data, faultline,
  otel-collector). Adding a component = adding a file.
- **Sync waves** order dependencies: operators/CRDs (-2) → NATS/collector (-1)
  → database (0) → app (1). A health customization makes a parent wait for a
  child Application to be *Healthy*, not merely created.
- `automated: {prune, selfHeal}`: manual edits are reverted; deleted files are
  removed from the cluster.
- **Least privilege** AppProject: allowed source repos, destination namespaces
  and cluster-scoped kinds only.
- **CI promotes by commit**: after build + Trivy scan, CI rewrites
  `deploy/envs/kind/faultline.yaml` `image.tag` and pushes. A deploy is a commit;
  a rollback is `git revert`.

## Alternatives considered
- **Flux**: equally good; Argo CD's UI and app health model are easier to demo
  and learn.
- **CI pushes to the cluster (`helm upgrade` from Actions)**: needs cluster
  credentials in CI, and drift is invisible. Pull-based keeps credentials in-cluster.
- **Argo CD Image Updater**: automates the tag bump, but hides the promotion
  from git history; a plain commit is more transparent.

## Consequences
- Proven: a manual `scale --replicas=5` was reverted in ~5 s; a bad image tag
  pushed to Git caused zero downtime (old pods kept serving, `maxUnavailable: 0`)
  and `git revert` restored health in ~100 s.
- Every push to main produces a CI commit on main: `git pull --rebase` before
  pushing. Deploy/docs-only pushes skip image builds (`paths-ignore`).
- Secrets are NOT in Git: created by `scripts/k8s-secrets.sh` (on AWS: External
  Secrets from Secrets Manager, Phase 7).
- Argo CD costs ~450 MB RAM on kind.
