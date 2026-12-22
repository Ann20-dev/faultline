SHELL := /bin/bash
UV ?= $(shell command -v uv || echo $(HOME)/.local/bin/uv)

# Secrets live in .env (git-ignored). Recipes load it in the shell with
# `$(LOAD_ENV)` instead of make variables, and recipes that use secrets
# start with '@' so make never echoes them into logs.
LOAD_ENV := set -a && . ./.env && set +a

APPS := payments-api payments-relay payments-processor ledger-worker ledger-relay provider-sim reconciler

.PHONY: help tools hooks env build up infra down reset logs test demo lint fmt

help: ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

tools: ## Install pinned, checksum-verified CLI tools into ~/.local/bin
	./scripts/install-tools.sh

hooks: ## Enable the gitleaks pre-commit hook
	git config core.hooksPath .githooks

env: ## Create/complete .env with random local secrets (never committed)
	@./scripts/ensure-env.sh

build: ## Build all service images
	docker compose build

up: env build ## Start the whole stack
	docker compose up -d --wait

infra: env ## Start only Postgres + NATS (and stop the apps, so tests own the data)
	docker compose stop $(APPS)
	docker compose up -d --wait postgres nats

logs: ## Follow app logs
	docker compose logs -f --tail=20 $(APPS)

down: ## Stop the local stack (keeps data)
	docker compose down

reset: ## Stop and DELETE local data
	docker compose down -v

test: infra ## Run all tests (stops the apps: tests and stack share the databases)
	@$(LOAD_ENV) && \
	PAYMENTS_DATABASE_URL="postgresql://payments:$${PAYMENTS_DB_PASSWORD}@127.0.0.1:55432/payments" \
	LEDGER_DATABASE_URL="postgresql://ledger:$${LEDGER_DB_PASSWORD}@127.0.0.1:55432/ledger" \
	PAYMENTS_PROVIDER_SECRET="$${PROVIDER_CALLBACK_SECRET}" \
	RECONCILER_PAYMENTS_DATABASE_URL="postgresql://reconciler:$${RECONCILER_DB_PASSWORD}@127.0.0.1:55432/payments" \
	RECONCILER_LEDGER_DATABASE_URL="postgresql://reconciler:$${RECONCILER_DB_PASSWORD}@127.0.0.1:55432/ledger" \
	  $(UV) run pytest -q services tests

demo: up ## Send real payments through the running stack, with provider chaos
	@$(LOAD_ENV) && \
	LEDGER_DATABASE_URL="postgresql://ledger:$${LEDGER_DB_PASSWORD}@127.0.0.1:55432/ledger" \
	  $(UV) run python scripts/demo.py

lint: ## Lint and format-check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Auto-format
	$(UV) run ruff format .
	$(UV) run ruff check --fix .
