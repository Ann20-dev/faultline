#!/usr/bin/env bash
# Build the whole local Kubernetes environment from nothing, in order:
#   cluster -> CNI (Calico) -> operators -> data layer -> secrets -> app.
# Re-runnable: every step is "create or update".
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=faultline
CALICO_VERSION=v3.33.1
CNPG_CHART=0.30.0
NATS_CHART=2.15.4
TAG="${TAG:-sha-$(git rev-parse --short=7 HEAD)}" # image tag to deploy

step() { printf '\n==> %s\n' "$*"; }

step "kind cluster"
if ! kind get clusters | grep -qx "$CLUSTER"; then
  kind create cluster --config deploy/kind/cluster.yaml
fi
kubectl config use-context "kind-$CLUSTER" >/dev/null

step "Calico (CNI + NetworkPolicy enforcement)"
kubectl apply --server-side -f \
  "https://raw.githubusercontent.com/projectcalico/calico/${CALICO_VERSION}/manifests/calico.yaml" >/dev/null
kubectl -n kube-system rollout status ds/calico-node --timeout=5m
kubectl wait --for=condition=Ready node --all --timeout=3m

step "Helm repositories"
helm repo add cnpg https://cloudnative-pg.github.io/charts >/dev/null 2>&1 || true
helm repo add nats https://nats-io.github.io/k8s/helm/charts/ >/dev/null 2>&1 || true
helm repo update cnpg nats >/dev/null

step "CloudNativePG operator"
helm upgrade --install cnpg cnpg/cloudnative-pg --version "$CNPG_CHART" \
  -n cnpg-system --create-namespace -f deploy/platform/cnpg-operator.values.yaml --wait --timeout 5m

step "Secrets (from local .env, never from git)"
./scripts/k8s-secrets.sh

step "NATS JetStream"
helm upgrade --install nats nats/nats --version "$NATS_CHART" \
  -n faultline-data -f deploy/platform/nats.values.yaml --wait --timeout 5m

step "Data layer (Postgres cluster, users, policies)"
helm upgrade --install faultline-data deploy/helm/faultline-data -n faultline-data --wait --timeout 8m

step "FaultLine app (image tag $TAG)"
helm upgrade --install faultline deploy/helm/faultline -n faultline \
  --set image.tag="$TAG" --wait --timeout 8m

step "Ready"
kubectl -n faultline get pods
echo "payments-api: http://127.0.0.1:8081   provider-sim: :8082   reconciler: :8083"
