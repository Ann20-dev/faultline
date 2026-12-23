#!/usr/bin/env bash
# Prove the NetworkPolicies: allowed paths open, everything else blocked.
# Each check launches a throwaway pod with a given identity (labels) and tries a
# TCP connection. Exit code 1 if any result differs from the expectation.
set -uo pipefail

fail=0
SECCTX='{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":10001,"seccompProfile":{"type":"RuntimeDefault"}}}}'

# check <namespace> <labels> <host> <port> <expect: OPEN|BLOCKED> <description>
check() {
  local got
  got=$(kubectl -n "$1" run "np-$RANDOM$RANDOM" --rm -i --restart=Never --quiet \
        --image=busybox:1.37 --labels="$2" --overrides="$SECCTX" -- \
        sh -c "nc -z -w 3 $3 $4 && echo OPEN || echo BLOCKED" 2>/dev/null | grep -oE 'OPEN|BLOCKED')
  got=${got:-BLOCKED} # no answer at all (e.g. DNS denied) also means blocked
  if [ "$got" = "$5" ]; then mark="ok  "; else mark="FAIL"; fail=1; fi
  printf '%s %-8s %s\n' "$mark" "$got" "$6"
}

PG=pg-rw.faultline-data.svc.cluster.local
NATS=nats.faultline-data.svc.cluster.local
PROVIDER_IP=$(kubectl -n faultline get pod -l app.kubernetes.io/name=provider-sim -o jsonpath='{.items[0].status.podIP}')

echo "-- an unknown pod in the app namespace (attacker / misconfigured)"
check faultline app=intruder "$PG" 5432 BLOCKED "intruder -> postgres"
check faultline app=intruder "$NATS" 4222 BLOCKED "intruder -> nats"
check faultline app=intruder "$PROVIDER_IP" 8000 BLOCKED "intruder -> provider-sim (by pod IP)"
check faultline app=intruder 1.1.1.1 443 BLOCKED "intruder -> internet"

echo "-- pods with a legitimate identity"
check faultline "app.kubernetes.io/name=ledger-worker,faultline.dev/postgres-client=true,faultline.dev/nats-client=true" \
  "$PG" 5432 OPEN "ledger-worker -> postgres"
check faultline "app.kubernetes.io/name=ledger-worker,faultline.dev/postgres-client=true,faultline.dev/nats-client=true" \
  "$NATS" 4222 OPEN "ledger-worker -> nats"
check faultline "app.kubernetes.io/name=ledger-worker,faultline.dev/postgres-client=true,faultline.dev/nats-client=true" \
  "$PROVIDER_IP" 8000 BLOCKED "ledger-worker -> provider-sim (not its job)"
check faultline "app.kubernetes.io/name=payments-processor,faultline.dev/postgres-client=true,faultline.dev/nats-client=true" \
  "$PROVIDER_IP" 8000 OPEN "payments-processor -> provider-sim"
check faultline "app.kubernetes.io/name=reconciler,faultline.dev/postgres-client=true" \
  "$NATS" 4222 BLOCKED "reconciler -> nats (read-only auditor needs no broker)"

echo "-- other namespaces"
check default app=outsider "$PG" 5432 BLOCKED "pod in 'default' -> postgres"

exit $fail
