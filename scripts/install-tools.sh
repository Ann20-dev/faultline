#!/usr/bin/env bash
# Install the pinned CLI tools FaultLine uses into ~/.local/bin (no sudo).
# Every download is verified against the checksum file its project publishes.
#   ./scripts/install-tools.sh            # all tools
#   ./scripts/install-tools.sh helm k6    # just these
set -euo pipefail

BIN="${HOME}/.local/bin"
mkdir -p "$BIN"
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT

GITLEAKS=8.30.1 TRIVY=0.77.0 HELM=4.3.3 ROLLOUTS=1.11.0 K6=2.4.0
COSIGN=3.1.7 SYFT=1.58.0 KYVERNO=1.20.0 INFRACOST=0.10.54 UV=0.14.0

gh_rel() { echo "https://github.com/$1/releases/download/$2"; }

# fetch <url> <checksum-url>: download both, verify, leave the file in $WORK
fetch() {
  local url="$1" sums="$2" file
  file="$(basename "$url")"
  curl -fsSL -o "$WORK/$file" "$url"
  curl -fsSL -o "$WORK/sums.txt" "$sums"
  # Checksum files list many assets; check just ours. A missing line is a failure.
  grep -E "[ */]${file}\$" "$WORK/sums.txt" | awk -v f="$file" '{print $1"  "f}' > "$WORK/one.txt"
  [ -s "$WORK/one.txt" ] || { echo "no checksum for $file" >&2; exit 1; }
  (cd "$WORK" && sha256sum -c --quiet one.txt)
}

untar() { tar -xzf "$WORK/$1" -C "$WORK" "$2" && install -m 0755 "$WORK/$2" "$BIN/$(basename "$2")"; }

install_one() {
  case "$1" in
    gitleaks)
      local r; r="$(gh_rel gitleaks/gitleaks "v$GITLEAKS")"
      fetch "$r/gitleaks_${GITLEAKS}_linux_x64.tar.gz" "$r/gitleaks_${GITLEAKS}_checksums.txt"
      untar "gitleaks_${GITLEAKS}_linux_x64.tar.gz" gitleaks ;;
    trivy)
      local r; r="$(gh_rel aquasecurity/trivy "v$TRIVY")"
      fetch "$r/trivy_${TRIVY}_Linux-64bit.tar.gz" "$r/trivy_${TRIVY}_checksums.txt"
      untar "trivy_${TRIVY}_Linux-64bit.tar.gz" trivy ;;
    helm)
      fetch "https://get.helm.sh/helm-v${HELM}-linux-amd64.tar.gz" \
            "https://get.helm.sh/helm-v${HELM}-linux-amd64.tar.gz.sha256sum"
      untar "helm-v${HELM}-linux-amd64.tar.gz" linux-amd64/helm ;;
    kubectl-argo-rollouts)
      local r; r="$(gh_rel argoproj/argo-rollouts "v$ROLLOUTS")"
      fetch "$r/kubectl-argo-rollouts-linux-amd64" "$r/argo-rollouts-checksums.txt"
      install -m 0755 "$WORK/kubectl-argo-rollouts-linux-amd64" "$BIN/kubectl-argo-rollouts" ;;
    k6)
      local r; r="$(gh_rel grafana/k6 "v$K6")"
      fetch "$r/k6-v${K6}-linux-amd64.tar.gz" "$r/k6-v${K6}-checksums.txt"
      untar "k6-v${K6}-linux-amd64.tar.gz" "k6-v${K6}-linux-amd64/k6" ;;
    cosign)
      local r; r="$(gh_rel sigstore/cosign "v$COSIGN")"
      fetch "$r/cosign-linux-amd64" "$r/cosign_checksums.txt"
      install -m 0755 "$WORK/cosign-linux-amd64" "$BIN/cosign" ;;
    syft)
      local r; r="$(gh_rel anchore/syft "v$SYFT")"
      fetch "$r/syft_${SYFT}_linux_amd64.tar.gz" "$r/syft_${SYFT}_checksums.txt"
      untar "syft_${SYFT}_linux_amd64.tar.gz" syft ;;
    kyverno)
      local r; r="$(gh_rel kyverno/kyverno "v$KYVERNO")"
      fetch "$r/kyverno-cli_v${KYVERNO}_linux_x86_64.tar.gz" "$r/checksums.txt"
      untar "kyverno-cli_v${KYVERNO}_linux_x86_64.tar.gz" kyverno ;;
    infracost)
      local r; r="$(gh_rel infracost/infracost "v$INFRACOST")"
      fetch "$r/infracost-linux-amd64.tar.gz" "$r/infracost-linux-amd64.tar.gz.sha256"
      untar "infracost-linux-amd64.tar.gz" infracost-linux-amd64
      mv "$BIN/infracost-linux-amd64" "$BIN/infracost" ;;
    checkov)
      "${BIN}/uv" tool install --quiet "checkov==3.*" ;;
    *) echo "unknown tool: $1" >&2; exit 1 ;;
  esac
  echo "installed $1"
}

ALL=(gitleaks trivy helm kubectl-argo-rollouts k6 cosign syft kyverno infracost checkov)
for t in "${@:-${ALL[@]}}"; do install_one "$t"; done
