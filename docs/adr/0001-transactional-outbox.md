# 0001. Transactional outbox for publishing events

- **Status:** accepted
- **Date:** 2026-12-23

## Context
payments-api must save a payment *and* tell the ledger about it. Postgres and
NATS cannot share a transaction, so any "write DB, then publish" ordering can
leave them inconsistent if the process or broker fails in between (dual write).
The core promise forbids losing an accepted payment.

## Decision
Write the event into an `outbox` table **in the same transaction** as the state
change. A separate relay publishes unpublished rows (`FOR UPDATE SKIP LOCKED`)
with `Nats-Msg-Id = outbox.id`, then marks them published. Every service that
publishes (payments-api, ledger-worker) has its own outbox.

## Alternatives considered
- **Dual write** (DB then broker): loses events on a crash between the two writes.
- **CDC with Debezium**: robust and no polling, but needs Kafka Connect and a
  replication slot; too heavy for a 7 GB laptop and adds operational surface.
- **Listen/notify only**: not durable; a missed notification is a lost event.

## Consequences
- Delivery is at-least-once; consumers must be idempotent (inbox table, unique steps).
- Polling adds up to ~0.5 s latency and a little DB load; acceptable here.
- Outbox backlog becomes a key health signal (`faultline_outbox_oldest_age_seconds`).
  The Phase 1 incident showed the relay can fail silently without it.
