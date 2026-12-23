#!/usr/bin/env bash
# make bad-deploy [FAULT=errors|latency|ledger]
#
# A bad release, delivered the way real ones are: through Git. Then measure
# whether the canary catches it, and how fast.
#   1. steady payment traffic starts (scripts/load.py)
#   2. a commit turns on the fault for payments-api; Argo CD syncs it
#   3. Argo Rollouts starts a canary (1 of 2 pods) + background analysis
#   4. we record when the analysis aborts the rollout (or not!)
#   5. `git revert` of that commit restores the stable version, through Git
# Output: .drills/bad-deploy-<fault>-<time>.json. Every number is measured.
# Don't run it under `timeout`: the snap kubectl loses its stdout there.
set -euo pipefail
cd "$(dirname "$0")/.."
FAULT="${1:-errors}"
case "$FAULT" in errors|latency|ledger) ;; *) echo "FAULT must be errors|latency|ledger"; exit 2;; esac
NS=faultline; RO=payments-api; ENV_FILE=deploy/envs/kind/faultline.yaml
mkdir -p .drills; TS=$(date -u +%Y%m%dT%H%M%SZ); OUT=".drills/bad-deploy-$FAULT-$TS.json"
step() { printf '\n==> %s\n' "$*"; }
t() { echo $(( $(date +%s) - T0 )); }
phase() { kubectl -n $NS get rollout $RO -o jsonpath='{.status.phase}/{.status.abort}/{.status.currentPodHash}' 2>/dev/null; }
push() { for i in 1 2 3 4; do git pull -q --rebase && git push -q && return 0; sleep 5; done; return 1; }
refresh() { kubectl -n argocd annotate app faultline argocd.argoproj.io/refresh=hard --overwrite >/dev/null; }

step "Preflight"
curl -sf 127.0.0.1:9091/-/ready >/dev/null || { echo "Prometheus not reachable: run make mon-up"; exit 1; }
[[ "$(phase)" == Healthy/* ]] || { echo "Rollout $RO is not Healthy: $(phase)"; exit 1; }
git diff --quiet && git diff --cached --quiet || { echo "Commit your work first: this drill commits to main."; exit 1; }
git pull -q --rebase
STABLE=$(phase | cut -d/ -f3); echo "stable revision: $STABLE"

step "Steady traffic (3 payments/s)"
set -a; . ./.env; set +a
kubectl -n faultline-data port-forward svc/pg-rw 55433:5432 >/dev/null 2>&1 & PF=$!
LOAD=""; BAD=""; REVERTED=""
cleanup() {
  [ -n "$LOAD" ] && kill "$LOAD" 2>/dev/null
  kill $PF 2>/dev/null || true
  # Safety net: never leave the bad version in Git, whatever made us exit.
  if [ -n "$BAD" ] && [ -z "$REVERTED" ]; then
    echo "!! exiting early: reverting $BAD"; git revert --no-edit "$BAD" >/dev/null && push && refresh
  fi
}
trap cleanup EXIT
sleep 3
LEDGER_DATABASE_URL="postgresql://ledger:${LEDGER_DB_PASSWORD}@127.0.0.1:55433/ledger" \
  LOAD_OUT=".drills/load-$TS.json" uv run python scripts/load.py >/dev/null 2>.drills/load-$TS.err & LOAD=$!
sleep 20 # baseline before the bad version arrives

step "Bad deploy via Git: faults.payments-api=$FAULT"
printf '\n# DRILL (make bad-deploy): reverted automatically.\nfaults:\n  payments-api: %s\n' "$FAULT" >> "$ENV_FILE"
git commit -qm "drill: bad deploy of payments-api (fault=$FAULT)" -- "$ENV_FILE"
BAD=$(git rev-parse HEAD); push; refresh; T0=$(date +%s)
echo "pushed $(git rev-parse --short "$BAD")"

step "Watching the canary"
last=""; canary_at=""; result="timeout"
while [ "$(t)" -lt 480 ]; do
  p=$(phase); [ "$p" != "$last" ] && echo "  t+$(t)s  phase/abort/revision = $p" && last=$p
  rev=$(cut -d/ -f3 <<<"$p")
  [ -z "$canary_at" ] && [ "$rev" != "$STABLE" ] && canary_at=$(t)
  if [[ "$p" == Degraded/true/* ]]; then result="aborted"; break; fi
  if [[ "$p" == Healthy/* ]] && [ -n "$canary_at" ] && [ "$rev" != "$STABLE" ]; then result="PROMOTED"; break; fi
  sleep 3
done
detected=$(t); DECIDED_EPOCH=$(date +%s)
AR=$(kubectl -n $NS get analysisrun --sort-by=.metadata.creationTimestamp -o name | tail -1)
# Through `cat`: the snap kubectl may not write to files under hidden dirs (.drills/).
kubectl -n $NS get "$AR" -o json | cat > ".drills/analysisrun-$TS.json"
python3 - ".drills/analysisrun-$TS.json" <<'PY'
import json, sys
ar = json.load(open(sys.argv[1]))
print(f"  analysis {ar['metadata']['name']}: {ar['status'].get('phase')}")
for m in ar["status"].get("metricResults", []):
    vals = [x.get("value") for x in m.get("measurements", [])][-4:]
    print(f"    {m['name']:16} {m['phase']:12} last values: {vals}")
PY

step "Rollback through Git: git revert"
git revert --no-edit "$BAD" >/dev/null; push; refresh; REVERTED=1; R0=$(date +%s)
until [[ "$(phase)" == Healthy/false/"$STABLE" ]]; do sleep 3; [ $(( $(date +%s) - R0 )) -gt 300 ] && break; done
restored=$(( $(date +%s) - R0 )); echo "  stable again after ${restored}s: $(phase)"
sleep 15 # let traffic show the recovery

kill "$LOAD"; wait "$LOAD" 2>/dev/null || true; LOAD=""
ISSUES=$(curl -s 127.0.0.1:8083/report | python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin)['issues']))")
python3 - "$OUT" "$FAULT" "$result" "${canary_at:-null}" "$detected" "$restored" ".drills/load-$TS.json" ".drills/analysisrun-$TS.json" "$ISSUES" "$DECIDED_EPOCH" <<'PY'
import json, sys
out, fault, result, canary_at, detected, restored, load, ar, issues, decided = sys.argv[1:]
ar = json.load(open(ar))
traffic = json.load(open(load))
last = traffic.get("last_5xx_epoch")
report = {
    "fault": fault, "result": result,
    "canary_started_at_s": None if canary_at == "null" else int(canary_at),
    "decision_at_s": int(detected),
    "rollback_via_git_s": int(restored),
    "failed_metrics": [m["name"] for m in ar["status"].get("metricResults", []) if m["phase"] == "Failed"],
    "user_errors_after_decision_s": None if last is None else round(last - int(decided), 1),
    "traffic": traffic,
    "reconciler_issues_after": {k: v for k, v in json.loads(issues).items() if v},
}
json.dump(report, open(out, "w"), indent=2)
print(json.dumps(report, indent=2))
PY
echo; echo "report: $OUT"
[ "$result" = aborted ]
