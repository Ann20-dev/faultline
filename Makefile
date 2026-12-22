SHELL := /bin/bash
UV ?= $(shell command -v uv || echo $(HOME)/.local/bin/uv)

# Secrets live in .env (git-ignored). Recipes load it in the shell with
# `$(LOAD_ENV)` instead of make variables, and recipes that use secrets
# start with '@' so make never echoes them into logs.
LOAD_ENV := set -a && . ./.env && set +a

.PHONY: help env up down reset test lint fmt

help: ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

env: ## Create/complete .env with random local secrets (never committed)
	@./scripts/ensure-env.sh

up: env ## Start the local stack
	docker compose up -d --wait

down: ## Stop the local stack (keeps data)
	docker compose down

reset: ## Stop and DELETE local data
	docker compose down -v

test: up ## Run all tests against the local stack
	@$(LOAD_ENV) && \
	PAYMENTS_DATABASE_URL="postgresql://payments:$${PAYMENTS_DB_PASSWORD}@127.0.0.1:55432/payments" \
	LEDGER_DATABASE_URL="postgresql://ledger:$${LEDGER_DB_PASSWORD}@127.0.0.1:55432/ledger" \
	PAYMENTS_PROVIDER_SECRET="$${PROVIDER_CALLBACK_SECRET}" \
	RECONCILER_PAYMENTS_DATABASE_URL="postgresql://reconciler:$${RECONCILER_DB_PASSWORD}@127.0.0.1:55432/payments" \
	RECONCILER_LEDGER_DATABASE_URL="postgresql://reconciler:$${RECONCILER_DB_PASSWORD}@127.0.0.1:55432/ledger" \
	  $(UV) run pytest -q services tests

lint: ## Lint and format-check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Auto-format
	$(UV) run ruff format .
	$(UV) run ruff check --fix .
