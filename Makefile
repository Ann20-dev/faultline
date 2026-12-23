SHELL := /bin/bash
UV ?= $(shell command -v uv || echo $(HOME)/.local/bin/uv)

# Secrets live in .env (git-ignored). Recipes load it in the shell with
# `$(LOAD_ENV)` instead of make variables, and recipes that use secrets
# start with '@' so make never echoes them into logs.
LOAD_ENV := set -a && . ./.env && set +a

APPS := payments-api payments-relay payments-processor ledger-worker ledger-relay provider-sim reconciler

.PHONY: help tools hooks env build up infra down reset logs test demo kind-up kind-down kind-demo argocd-password netpol-test lint fmt rules-test grafana-password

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

# ---------------- Kubernetes (kind) ----------------
KIND_DEMO_ENV = DEMO_API=http://127.0.0.1:8081 DEMO_PROVIDER=http://127.0.0.1:8082 DEMO_RECONCILER=http://127.0.0.1:8083

kind-up: env ## Create the kind cluster and deploy everything (TAG=sha-xxxxxxx to pick images)
	./scripts/kind-up.sh

argocd-password: ## Print the initial Argo CD admin password
	@kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo

kind-down: ## Delete the kind cluster
	kind delete cluster --name faultline

kind-demo: ## Run the demo against the kind cluster
	@$(LOAD_ENV) && \
	(kubectl -n faultline-data port-forward svc/pg-rw 55433:5432 >/dev/null 2>&1 & echo $$! > .pf.pid) && sleep 3 && \
	$(KIND_DEMO_ENV) LEDGER_DATABASE_URL="postgresql://ledger:$${LEDGER_DB_PASSWORD}@127.0.0.1:55433/ledger" \
	  $(UV) run python scripts/demo.py; status=$$?; kill $$(cat .pf.pid) 2>/dev/null; rm -f .pf.pid; exit $$status

netpol-test: ## Prove NetworkPolicies: allowed paths open, everything else blocked
	./scripts/netpol-test.sh

lint: ## Lint and format-check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Auto-format
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

PROMTOOL := docker run --rm -u $$(id -u) -v $(CURDIR)/.rules:/w:ro --entrypoint promtool quay.io/prometheus/prometheus:v3.9.1

rules-test: ## Render the SLO/alert rules from the chart, then lint + unit-test them
	@mkdir -p .rules && helm template x deploy/helm/faultline -s templates/slo-rules.yaml \
	  | uv run --no-project --with pyyaml python -c "import sys,yaml; d=yaml.safe_load(sys.stdin); yaml.safe_dump({'groups': d['spec']['groups']}, sys.stdout)" > .rules/rules.yaml
	@cp tests/prometheus/slo_test.yaml .rules/ && chmod -R a+r .rules
	@$(PROMTOOL) check rules /w/rules.yaml
	@$(PROMTOOL) test rules /w/slo_test.yaml
