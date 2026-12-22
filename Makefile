SHELL := /bin/bash
UV ?= $(shell command -v uv || echo $(HOME)/.local/bin/uv)
-include .env
export

.PHONY: help env up down reset test lint fmt

help: ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

env: .env ## Generate .env with random local passwords (never committed)

# A real file target: because .env is also `-include`d, make builds it first
# and then re-reads itself, so the passwords are available in the same run.
.env:
	@p() { openssl rand -hex 16; }; \
	{ echo "POSTGRES_PASSWORD=$$(p)"; \
	  echo "PAYMENTS_DB_PASSWORD=$$(p)"; \
	  echo "LEDGER_DB_PASSWORD=$$(p)"; } > .env; \
	chmod 600 .env; echo "wrote .env"

up: env ## Start the local stack
	docker compose up -d --wait

down: ## Stop the local stack (keeps data)
	docker compose down

reset: ## Stop and DELETE local data
	docker compose down -v

test: up ## Run all tests against the local stack
	@# '@' hides the command: it contains a password. Never echo secrets into logs.
	@PAYMENTS_DATABASE_URL="postgresql://payments:$${PAYMENTS_DB_PASSWORD}@127.0.0.1:55432/payments" \
	 LEDGER_DATABASE_URL="postgresql://ledger:$${LEDGER_DB_PASSWORD}@127.0.0.1:55432/ledger" \
	  $(UV) run pytest -q services tests

lint: ## Lint and format-check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Auto-format
	$(UV) run ruff format .
	$(UV) run ruff check --fix .
