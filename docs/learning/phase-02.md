# Phase 2: CI with GitHub Actions

**Status:** complete (2026-12-23). Pipeline green on `main`; images public on GHCR.
Repo: https://github.com/Ann20-dev/faultline

## The problem it solves
"Works on my laptop" is not evidence. CI runs the same checks on every change,
on a clean machine, so a broken test, a leaked secret or a vulnerable image is
caught **before** it reaches the registry or a cluster.

## The pipeline ([.github/workflows/ci.yml](../../.github/workflows/ci.yml))
```
push / PR ──► secrets (gitleaks, full history)
          ├─► lint (ruff)                         all three must pass
          └─► test (make test: real Postgres+NATS) ─────┐
                                                        ▼
              build + scan × 4 services (matrix) ──► Trivy: fixable HIGH/CRITICAL = fail
                                                        │ main only, scan passed
                                                        ▼
                                  push ghcr.io/ann20-dev/faultline-<svc>:sha-<7> and :main
```

## Concepts
| Concept | One-liner |
|---|---|
| Shift left | Find problems as early (cheaply) as possible: pre-commit hook → CI → registry → cluster |
| Matrix build | One job definition, N parallel jobs (one per service) |
| Scan before push | Only images that passed Trivy ever reach the registry |
| `--ignore-unfixed` | Fail only on vulnerabilities that have a fix; unfixed ones are tracked, not blocking |
| Immutable tags | `sha-abc1234` always means the same image; `main` moves (for humans only) |
| Least-privilege token | Workflow default `contents: read`; only the build job may write packages |
| SHA-pinned actions | Tags can be rewritten by an attacker; a commit SHA cannot |
| Verified tool install | Download release + checksum file, `sha256sum -c`, then install |
| Dependabot | Weekly PRs for Actions, Python deps, base image; CI vets each one |

## Things that actually happened (good interview stories)
1. **5 HIGH CVEs we didn't choose.** Trivy flagged `urllib3`, `msgpack`,
   `setuptools`: none are our dependencies. They were **pip's vendored copies**
   inside the official Python base image. The app never runs pip, so the
   runtime stage deletes it → 0 fixable HIGH/CRITICAL. *Lesson: your image
   contains things you didn't pick; scan the image, not just your lockfile.*
2. **A secret scanner "missed" a secret.** The test used AWS's documentation
   example key (`...EXAMPLEKEY`), which gitleaks deliberately allowlists.
   A realistic random token was blocked. *Lesson: test your controls with
   realistic data; a passing check can mean a bad test.*
3. **`unknown blob` on the first push.** Four parallel jobs pushed images that
   share base layers into four brand-new GHCR packages; the registry tried to
   mount a layer another job hadn't finished uploading. Fixed with retry +
   backoff (pushes are idempotent).

## Interview questions (with model answers)
1. **Why pin GitHub Actions to a commit SHA?**
   Tags are mutable. If an action's repo is compromised, the attacker can move
   `v4` to malicious code and every workflow using `@v4` runs it with your
   secrets (this happened to popular actions in 2025-26). A SHA is
   content-addressed. Dependabot keeps pinned SHAs up to date.
2. **What does Trivy scan, and why `--ignore-unfixed`?**
   OS packages and language packages inside the image (plus secrets with
   `--scanners secret`). Failing on unfixed CVEs blocks every build with
   nothing you can do; failing on fixable ones forces the upgrade that exists.
   Unfixed ones are still visible in the report.
3. **Why push images only after the scan, and only from main?**
   The registry is what clusters pull from. Anything in it can be deployed, so
   it must contain only reviewed, tested, scanned images. PR builds still run
   the scan so problems show up in review.
4. **Your CI needs a database. How did you do it?**
   The test job runs `make test`, the same command as a laptop: Docker Compose
   starts real Postgres and NATS, `make env` generates throwaway secrets. Real
   infrastructure catches what mocks hide (races, constraints, transactions).
5. **Where do secrets live, and how do you stop them leaking?**
   Never in git: local `.env` (git-ignored, generated), Kubernetes Secrets
   created from it, Secrets Manager on AWS. gitleaks runs as a pre-commit hook
   and over the full history in CI; `make` recipes that use secrets don't echo.
