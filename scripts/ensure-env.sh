#!/usr/bin/env bash
# Make sure .env has every secret the stack needs. Adds missing ones with random
# values; never changes or prints existing ones. .env is git-ignored.
set -euo pipefail
cd "$(dirname "$0")/.."
touch .env && chmod 600 .env
for key in POSTGRES_PASSWORD PAYMENTS_DB_PASSWORD LEDGER_DB_PASSWORD RECONCILER_DB_PASSWORD PROVIDER_CALLBACK_SECRET GRAFANA_ADMIN_PASSWORD; do
  if ! grep -q "^${key}=" .env; then
    echo "${key}=$(openssl rand -hex 16)" >> .env
    echo "added ${key} to .env"
  fi
done
