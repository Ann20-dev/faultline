# FaultLine — Plan

A simulated mobile-money payments platform that proves its own reliability.
Fake money only.

**Core promise:** under load, failures and bad deploys:
1. no accepted payment is lost,
2. no payment is processed twice,
3. the ledger always balances.

Every phase ends with *evidence* for that promise, not just "it runs".

---

## 0. Environment check (2026-12-23)

| Item | Found | Impact |
|---|---|---|
| OS | Ubuntu 26.04.1 LTS, x86_64 | fine |
| CPU | 8 cores | fine |
| Disk | 146 GB free | fine |
| **RAM** | **6.8 GiB total, ~1.4 GiB free, swap 3.4/4 GiB used** | **main constraint, see §2** |
| Docker | 29.1.3 + Compose 2.40 | fine, user is in `docker` group |
| kind / kubectl | 0.33.0 / 1.35 | fine |
| Terraform | 1.16.5 | fine (has native S3 state locking) |
| AWS CLI | 2.42 (`~/.aws/config` exists, no static keys file) | check login method in Phase 7 |
| git / gh / make / jq | present, gh logged in | fine |
| Python | 3.14 (system) | images will pin their own Python |
| Missing | uv, helm, argocd, kubectl-argo-rollouts, k6, trivy, syft, cosign, kyverno CLI, checkov, infracost, yq, nats CLI, gitleaks | installed **only when the phase needs them**, into `~/.local/bin` (no sudo), checksums verified |

Also found: an existing kind cluster **`sacco`** is running. I will not touch it.

---

## 1. Architecture

```
  client / k6
      │  POST /payments  (Idempotency-Key header)
      ▼
┌──────────────┐   1 DB transaction:            ┌──────────────┐
│ payments-api │── payment + idempotency key ──►│  Postgres    │
│  (FastAPI)   │   + outbox row                 │  db: payments│
└──────┬───────┘                                │  db: ledger  │
       │ outbox relay publishes                 └──────▲───────┘
       │ (Nats-Msg-Id = event id → JetStream dedupe)   │
       ▼                                               │
┌──────────────┐  payment.accepted   ┌───────────────┐ │ double-entry,
│ NATS         │────────────────────►│ ledger-worker │─┘ unique per
│ JetStream    │◄────────────────────│               │   (payment, step)
└──────────────┘  payment.settled    └──────┬────────┘
       ▲                                    │ charge (idempotent on payment_id)
       │ outbox                             ▼
┌──────┴───────┐  callback (maybe ┌──────────────┐
│ payments-api │◄─ duplicated,    │ provider-sim │  configurable delay,
│ /callbacks   │   late, or lost) │              │  errors, duplicates, outage
└──────────────┘                  └──────────────┘

┌──────────────┐  reads both DBs + provider-sim's settlement report
│  reconciler  │  → Prometheus metrics:
└──────────────┘    ledger_imbalance, stuck_payments, duplicate_postings,
                    provider_mismatch
```

**How each part of the promise is enforced:**
- *Not lost:* a payment is "accepted" only after it and its outbox event are
  committed **together**. If NATS is down, the event waits in the outbox.
- *Not twice:* idempotency keys at the API, JetStream message dedupe,
  unique constraints in the ledger (an inbox/dedupe table), and an
  idempotent provider call. That is four layers, and each one is tested.
- *Balanced:* every ledger transaction is written as entries that sum to zero.
  A DB constraint/trigger enforces it and the reconciler checks it again
  from outside.

Wallet flow (fake KES): customer wallet → `suspense` (on accept) →
merchant wallet (on provider success) or back to customer (on failure).

Services: Python 3.13 images, FastAPI, SQLAlchemy 2 + asyncpg, nats-py,
prometheus-client, OpenTelemetry SDK, pytest, ruff, `uv` for lockfiles.

---

## 2. Working within 6.8 GiB RAM

The full stack doesn't fit comfortably if everything runs at once. Strategy:

- **One single-node kind cluster** (`faultline`), with strict resource
  limits on everything.
- **Run only what the current phase needs.** `make up PROFILE=core|obs|full`.
- Trimmed components: Argo CD without Dex, notifications or ApplicationSet;
  Prometheus with 6h retention; Loki and Tempo as single binaries;
  Alertmanager tiny.
- Before cluster work, you'll likely need to **stop the `sacco` cluster**
  (`docker stop sacco-control-plane`) and close some browser tabs. That's your
  call each time; I won't do it for you.

Rough budget for the "full" profile: ~3.5–4 GiB. Phases 1–2 (Docker
Compose) need well under 1 GiB.

---

## 3. Repository layout

```
services/{payments-api,ledger-worker,provider-sim,reconciler}/
libs/common/            shared models, telemetry setup
tests/                  unit, integration (compose), property tests
deploy/helm/faultline/  one chart, a sub-template per service
deploy/argocd/          Application / app-of-apps
deploy/platform/        observability, rollouts, kyverno values
infra/terraform/        bootstrap/ (state bucket), envs/demo/, modules/
gameday/                k6 scripts, fault injectors, report generator
docs/adr/  docs/learning/  docs/demo-script.md
.github/workflows/
Makefile  PLAN.md  README.md
```

---

## 4. Phases

Each phase follows the teaching loop:
**Before** (problem, concepts, alternatives) → **During** (small steps, you
write one key piece, hints first) → **After** (proof, then I secretly break
something and you debug it) → **Finish** (5 interview questions, one at a time,
with notes in `docs/learning/phase-NN.md`). We only move on when you say so.

| # | Deliverable | Proof it works | The piece **you** write |
|---|---|---|---|
| 1 | 4 services + Postgres + NATS in Docker Compose; one payment flows end to end; tests | Integration test: same key sent 10× = 1 payment; duplicate callbacks = 1 settlement; ledger sums to 0 | The idempotent "accept payment" transaction (key + payment + outbox in one commit) |
| 2 | GitHub Actions: ruff, pytest (with service containers), image build, Trivy (fail on HIGH/CRITICAL), gitleaks; images pushed to GHCR | Green run on a PR, red run on a planted vuln/secret | The Trivy job + its failure policy |
| 3 | kind cluster, Helm chart, readiness/liveness/startup probes, requests/limits, default-deny NetworkPolicies, PodDisruptionBudgets | `helm test`; a pod that isn't allowed to reach Postgres gets blocked | The NetworkPolicy set |
| 4 | Argo CD syncs from Git; app-of-apps; self-heal | Manual `kubectl edit` gets reverted; a Git revert rolls back | The Argo CD `Application` |
| 5 | Prometheus, Grafana, Loki, Tempo + OTel Collector; RED dashboards; SLOs (availability, latency, ledger correctness); multi-window burn-rate alerts | Trace from API → NATS → worker; an alert fires under injected errors | The burn-rate alert PromQL |
| 6 | Argo Rollouts canary (10→25→50→100) with AnalysisTemplates on error rate, p99 latency, and `ledger_imbalance == 0`; `make bad-deploy` ships a version with a subtle ledger bug | `make bad-deploy` → auto-abort → rollback, zero imbalance left behind | The ledger-mismatch AnalysisTemplate |
| 7 | Terraform: VPC across 2 AZs (private subnets for nodes and DB), EKS, RDS Multi-AZ, ECR, Secrets Manager + External Secrets, S3 remote state with native lockfile, least-privilege IAM, EKS Pod Identity, GitHub OIDC (no static keys), Checkov + Infracost in CI, budget alert; `make cloud-up` / `make cloud-down` | `terraform plan` + Infracost shown **before** any apply; `cloud-down` reports zero leftovers | The Pod Identity IAM policy (least privilege) |
| 8 | `make gameday`: k6 steady load while the script does pod kills, network latency (Toxiproxy), provider outage, DB failover (CloudNativePG locally, RDS forced failover on AWS); HTML report | Report generated from **real** Prometheus/k6 data: recovery time per fault, error %, ledger verdict | The recovery-time measurement |
| 9 | SBOM (Syft, attached as an attestation), keyless Cosign signing in CI, Kyverno policies: signed images only, no `:latest`, limits required | An unsigned image gets rejected by the cluster | The Kyverno verifyImages policy |
| 10 | README, architecture diagram, ADRs (written along the way), 5-minute demo script | A dry run of the demo, timed | One ADR + the demo script draft |

### Key design choices (each gets an ADR, and we discuss alternatives in "Before")
- Outbox pattern vs dual-write vs CDC (Debezium)
- NATS JetStream vs Kafka vs SQS
- Locally: Postgres via CloudNativePG (real failover on kind) instead of a plain StatefulSet
- Faults: Toxiproxy + `kubectl delete` (light, explicit) instead of Chaos Mesh (heavy for 7 GiB)
- Canary: replica-based weights (no service mesh) and why that's acceptable here
- Ingress: Gateway API locally; AWS Load Balancer Controller on EKS
- Terraform state: S3 `use_lockfile` (no DynamoDB needed on TF ≥ 1.10)
- One NAT gateway (cost) vs one per AZ (resilience): a documented trade-off

---

## 5. AWS safety and cost

- **Nothing is applied, destroyed or changed in AWS without me first showing
  you the `terraform plan`, the Infracost estimate, and asking for your
  approval.** Read-only commands (e.g. `aws sts get-caller-identity`) are the
  only exception, and I'll tell you when I run them.
- Same-day lifecycle: `make cloud-up` → demo / gameday → `make cloud-down`.
- `make cloud-down` order: delete Kubernetes LoadBalancers/Ingresses first (so
  their ALBs go away), then `terraform destroy`, then a **leftover scan** of
  EKS, EC2, EBS volumes, ELB/ALB/NLB, NAT gateways, Elastic IPs, ENIs, RDS
  instances and snapshots, Secrets, ECR repos, CloudWatch log groups, plus a
  Resource Groups Tagging API search for `Project=faultline`. If anything
  is left, it exits non-zero.
- The only long-lived resources: the state S3 bucket and a budget alert (cents a month).
- **Rough** estimate (us-east-1, on-demand), to be replaced with Infracost numbers:
  EKS control plane $0.10/h + 2× t3.medium ~$0.17/h + RDS db.t3.micro
  Multi-AZ ~$0.04/h + NAT ~$0.05/h + ALB ~$0.03/h ≈ **$0.40–0.55/hour,
  so about $2–4 for a 5-hour demo day.** EKS creation alone takes ~15 min.
- Budget alert at a threshold you choose (e.g. $10/month). Your email goes in
  an un-committed `terraform.tfvars`.

## 6. Secrets and git hygiene
- `.gitignore` covers `.env`, `*.tfvars`, `*.tfstate*`, kubeconfigs and keys.
- gitleaks runs as a pre-commit hook **and** in CI.
- Local secrets: generated `.env` (ignored). Kubernetes: Secrets created by
  `make`, never written to the repo. AWS: Secrets Manager + External Secrets.
  CI: GitHub OIDC, no stored AWS keys.
- Commit after every working step, with small descriptive messages.

---

## 7. Questions for you before starting

1. **GitHub repo:** may I create `Ann20-dev/faultline` with `gh`? Public
   (good for interviews, and Argo CD/GHCR are simpler) or private?
2. **AWS region:** us-east-1 (cheapest), eu-west-1, or af-south-1 (closer to a
   mobile-money story, but pricier)?
3. **Pace:** one phase per session, or do you want to stop at each small step
   inside a phase?
4. Anything you already know well and want to skim (e.g. Docker basics)?
