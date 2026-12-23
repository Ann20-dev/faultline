#!/usr/bin/env bash
# Build the local Kubernetes environment from nothing (GitOps).
#
# This script does only what Argo CD cannot do for itself:
#   cluster -> CNI (Calico) -> Secrets (from local .env) -> Argo CD -> root app
# Argo CD then installs everything else FROM GIT, in sync waves:
#   cnpg operator (-2) -> nats (-1) -> faultline-data (0) -> faultline (1)
# Re-runnable: every step is "create or update".
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=faultline
CALICO_VERSION=v3.33.1
ARGOCD_CHART=10.20.13

step() { printf '\n==> %s\n' "$*"; }

step "kind cluster"
if ! kind get clusters | grep -qx "$CLUSTER"; then
  kind create cluster --config deploy/kind/cluster.yaml
fi
kubectl config use-context "kind-$CLUSTER" >/dev/null
# Hard memory cap on the node container: if the cluster overshoots, the kernel
# OOM-kills pods INSIDE kind instead of the editor/browser on the host
# (docs/adr/0008). Raise it only if `free -m` shows room.
docker update --memory "${KIND_MEMORY:-3584m}" --memory-swap "${KIND_MEMORY:-3584m}" "$CLUSTER-control-plane" >/dev/null

step "Calico (CNI + NetworkPolicy enforcement)"
kubectl apply --server-side -f \
  "https://raw.githubusercontent.com/projectcalico/calico/${CALICO_VERSION}/manifests/calico.yaml" >/dev/null
kubectl -n kube-system rollout status ds/calico-node --timeout=5m
kubectl wait --for=condition=Ready node --all --timeout=3m

step "Secrets (from local .env, never from git)"
./scripts/k8s-secrets.sh

step "Argo CD"
helm repo add argo https://argoproj.github.io/argo-helm >/dev/null 2>&1 || true
helm repo update argo >/dev/null
helm upgrade --install argocd argo/argo-cd --version "$ARGOCD_CHART" \
  -n argocd --create-namespace -f deploy/platform/argocd.values.yaml --wait --timeout 8m

step "Hand over to Git (AppProject + root app-of-apps)"
kubectl apply -f deploy/argocd/project.yaml -f deploy/argocd/root.yaml

step "Waiting for Argo CD to sync every application from Git"
for app in cnpg nats faultline-data faultline; do
  until kubectl -n argocd get application "$app" >/dev/null 2>&1; do sleep 5; done
  kubectl -n argocd wait application "$app" --timeout=15m \
    --for=jsonpath='{.status.health.status}'=Healthy
  echo "  $app: Healthy"
done

step "Ready"
kubectl -n argocd get applications
echo "Argo CD UI: https://127.0.0.1:8443  (user admin, password: make argocd-password)"
echo "payments-api: http://127.0.0.1:8081   provider-sim: :8082   reconciler: :8083"
echo "Monitoring (host): make mon-up -> Grafana http://127.0.0.1:3000"
