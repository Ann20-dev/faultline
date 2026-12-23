#!/usr/bin/env bash
# Create/refresh the Kubernetes Secrets from the local .env (never committed).
# Uses `kubectl create --dry-run | kubectl apply` so it is idempotent, and passes
# values via files/stdin-free --from-literal inside this process only (they are
# not echoed). On AWS, External Secrets Operator fills the same Secrets from
# AWS Secrets Manager instead.
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/ensure-env.sh >/dev/null
set -a; . ./.env; set +a

apply() { kubectl apply -f - >/dev/null; }

for ns in faultline faultline-data; do
  kubectl create namespace "$ns" --dry-run=client -o yaml | apply
done

kubectl -n faultline-data create secret generic pg-superuser --type=kubernetes.io/basic-auth \
  --from-literal=username=postgres --from-literal=password="$POSTGRES_PASSWORD" \
  --dry-run=client -o yaml | apply
kubectl -n faultline-data create secret generic pg-payments --type=kubernetes.io/basic-auth \
  --from-literal=username=payments --from-literal=password="$PAYMENTS_DB_PASSWORD" \
  --dry-run=client -o yaml | apply
kubectl -n faultline-data create secret generic pg-roles \
  --from-literal=ledger-password="$LEDGER_DB_PASSWORD" \
  --from-literal=reconciler-password="$RECONCILER_DB_PASSWORD" \
  --dry-run=client -o yaml | apply
kubectl -n faultline create secret generic faultline-secrets \
  --from-literal=payments-db-password="$PAYMENTS_DB_PASSWORD" \
  --from-literal=ledger-db-password="$LEDGER_DB_PASSWORD" \
  --from-literal=reconciler-db-password="$RECONCILER_DB_PASSWORD" \
  --from-literal=provider-callback-secret="$PROVIDER_CALLBACK_SECRET" \
  --dry-run=client -o yaml | apply
echo "secrets applied to faultline and faultline-data"
