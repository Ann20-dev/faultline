# 0006. CI supply-chain basics: SHA-pinned actions, verified tools, scan-before-push

- **Status:** accepted
- **Date:** 2026-12-23

## Context
CI has credentials (GHCR write) and builds what we deploy. In 2025-2026, several
popular GitHub Actions had their version tags rewritten to steal CI secrets.

## Decision
- Pin every third-party Action to a full commit SHA (Dependabot bumps them).
- Install scanners (Trivy, gitleaks) from release binaries verified against
  published checksums (`scripts/install-tools.sh`), not via third-party Actions.
- Default `GITHUB_TOKEN` is read-only; only the build job gets `packages: write`.
- Images are pushed only from `main` and only after Trivy passes (fixable
  HIGH/CRITICAL fail the build). gitleaks runs in a pre-commit hook and in CI.

## Alternatives considered
- **Tags (`@v4`)**: convenient, but mutable.
- **Scan after push**: a vulnerable image is already in the registry.

## Consequences
- Updates need Dependabot PRs instead of happening silently.
- Phase 9 adds the next layers: SBOM, Cosign signatures, Kyverno admission checks.
