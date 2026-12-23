-- Carry the W3C trace context with each event, so one trace follows a payment
-- across the outbox, NATS and every consumer (see faultline_common.telemetry).
ALTER TABLE outbox ADD COLUMN trace_context jsonb;
