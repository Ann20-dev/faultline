# 0002. NATS JetStream as the event broker

- **Status:** accepted
- **Date:** 2026-12-23

## Context
Services communicate through events that must survive restarts and be
redelivered until processed. The broker must run in ~128 MB locally and on EKS.

## Decision
NATS JetStream: one file-backed stream `PAYMENTS` (`payments.>`), a 10-minute
duplicate window keyed on `Nats-Msg-Id`, durable **pull** consumers with explicit
acks, `ack_wait` 30 s and exponential-backoff naks.

## Alternatives considered
- **Kafka**: industry standard, strong ordering and replay, but heavy (JVM or
  KRaft cluster) for a laptop; overkill for this throughput.
- **RabbitMQ**: mature, but per-message dedupe is not built in.
- **AWS SQS/SNS**: managed and cheap, but cloud-only: breaks the kind-first workflow.

## Consequences
- Small footprint (~10 MB idle); simple ops.
- Single replica locally: a NATS outage pauses processing (no loss: outboxes buffer).
  Production would run 3 replicas for stream replication.
- Ordering is per stream, not per payment; handlers don't rely on global order.
