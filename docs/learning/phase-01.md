# Phase 1: One payment end to end

**Status:** complete (2026-12-23). 47 tests passing; `make demo` holds the core promise under provider chaos.

## What we built
- **payments-api** (FastAPI): idempotency keys, transactional outbox, signed provider callbacks, `GET /payments/{id}`
- **payments-relay / ledger-relay**: publish outbox rows to NATS JetStream (`Nats-Msg-Id` dedupe)
- **payments-processor**: charges the provider; **sweeper** recovers lost callbacks
- **ledger-worker**: double-entry ledger (RESERVE → SETTLE / REVERSE) enforced by Postgres
- **provider-sim**: configurable delays, declines, 500s, outages, duplicate and lost callbacks
- **reconciler**: read-only audit of payments vs ledger vs provider; Prometheus metrics
- Multi-stage, non-root Docker images; full stack in Compose (~330 MB RAM)

## Key concepts (one line each)
| Concept | One-liner |
|---|---|
| Idempotency key | Client-chosen ID; same key ⇒ same result, enforced by a UNIQUE constraint |
| Check-then-act race | SELECT-then-INSERT lets concurrent requests both pass; let the DB decide (`ON CONFLICT`) |
| Dual-write problem | Two systems, no shared transaction ⇒ any failure between writes leaves them inconsistent |
| Transactional outbox | Write the event in the same DB transaction as the change; a relay publishes it later |
| At-least-once | Delivery guaranteed, duplicates possible. Exactly-once *effect* = at-least-once + idempotent consumers |
| Inbox table | Consumer records processed event IDs in the same transaction as the work |
| Ack after commit | Worst case becomes a duplicate (handled), never a loss |
| Conditional transition | `UPDATE … WHERE status IN (…)` succeeds once: idempotency without a dedupe table |
| Double-entry | Every transaction's entries sum to 0; balance = sum of entries |
| Deferred constraint trigger | Checks the sum at COMMIT, after all legs are inserted |
| Append-only ledger | Never UPDATE/DELETE entries; post a reversing transaction instead |
| Row lock (`FOR UPDATE`) | Serialises spending from one wallet ⇒ no concurrent overdraft |
| `FOR UPDATE SKIP LOCKED` | Several relays share work without blocking or double-sending |
| HMAC webhook signature | Verify raw bytes with a shared secret; constant-time compare |
| Push + pull | Never rely on webhooks alone; poll for stuck states (sweeper) |
| Reconciler | Independent, read-only, never repairs; grace period avoids false alarms |
| Multi-stage build | Ship only the runtime artefacts; smaller image, fewer CVEs |

## Incident drill: "the relay can't reach NATS"
- **Break:** `payments-relay` had `PAYMENTS_NATS_URL=nats://nats:4223` (NATS listens on 4222).
- **Symptom:** payments stuck in `ACCEPTED`; `outbox WHERE published_at IS NULL` growing.
- **Found via:** payment status → outbox backlog → `docker compose logs payments-relay` → `ConnectionRefusedError … 4223` → compare env with `ledger-relay`.
- **Why nothing was lost:** events were committed in the outbox with their payments; 5 payments sent during the outage all completed after the fix.
- **Lessons:**
  - "Up" ≠ working. Workers need a readiness signal (Phase 3).
  - Alert on outbox lag within seconds; the reconciler's 2-minute `stuck` check is too slow (Phase 5).
  - Best fix removed the override so there is one source of truth for config.

## Interview questions: my answers and the model answers

My pattern: **the core idea is right every time; add depth with *what → why → example from FaultLine*.** Always finish with "…and I handle it by ___".

### 1. Broker down for 10 minutes: why was nothing lost? (6/10)
- **Mine:** "the events were saved in the outbox first"
- **Missing:** *same transaction*; what happens on recovery (drain, possible duplicates, why safe); improvement (alert on outbox age).
- **Model:** Payment and event commit in one transaction (outbox). Relay retries with backoff; rows stay unpublished, nothing in memory. On recovery the backlog drains; duplicates from crash-after-ack are dropped by JetStream Msg-Id and consumer inbox. At-least-once + idempotent consumers. Add an outbox-age alert.

### 2. Double-entry, and guaranteeing balance despite bugs (5/10)
- **Mine:** "the database trigger checks sums to zero"
- **Missing:** definition of double-entry; *deferred to commit*; append-only; unique steps; reconciler.
- **Model:** Money only moves; entries per transaction sum to 0. Enforced in Postgres: deferred constraint trigger at commit, append-only triggers, UNIQUE(payment_id, step). Verified from outside by a read-only reconciler exporting `faultline_core_promise_ok`.

### 3. At-least-once vs exactly-once (3/10)
- **Mine:** "messages can arrive twice"
- **Missing:** why exactly-once delivery is impossible; how the consumer handles duplicates.
- **Model:** Sender can't distinguish a lost message from a lost ack, so it resends. Exactly-once *effect* = at-least-once delivery + idempotent processing: inbox table, UNIQUE(payment_id, step), ack after commit; JetStream dedupe as a bonus.

### 4. What goes wrong with webhooks? (4/10)
- **Mine:** "callbacks can be duplicated or lost"
- **Missing:** the fixes, plus late / forged / contradicting / our-endpoint-down.
- **Model:** Duplicate & late → conditional UPDATE. Lost → sweeper polls provider. Forged → HMAC over raw body, constant-time compare. Contradicting → not applied, flagged CONFLICT, caught by reconciler. Endpoint down → provider retries + sweeper. "Webhooks are untrusted, unreliable hints."

### 5. Dockerfile: multi-stage, non-root, dependency layer first (5/10)
- **Mine:** "smaller image, more security, faster builds with caching"
- **Missing:** the mechanism behind each.
- **Model:** Build stage has tooling; runtime copies only the venv ⇒ smaller attack surface, fewer CVEs; one image per service. Non-root uid 10001 limits damage from code execution; enforced later by `runAsNonRoot`. Layers rebuild from the first change; deps change rarely ⇒ code edits rebuild in seconds; `--frozen` ⇒ reproducible.

## Commands I should remember
```bash
make up / make demo / make test / make logs / make reset
docker compose ps
docker compose logs <service> --tail=30
docker compose exec <service> env | grep NATS
docker compose exec postgres psql -U payments -d payments
curl -s 127.0.0.1:8003/report | jq
```

## Open follow-ups
- Phase 3: worker readiness probes ("Up" ≠ working)
- Phase 5: outbox-lag and reconciler-staleness alerts
- Phase 9: consider distroless runtime image
