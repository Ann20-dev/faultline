-- payments-api schema. Money is stored in minor units (cents) as BIGINT:
-- never use FLOAT for money (0.1 + 0.2 != 0.3).

CREATE TABLE payments (
    id               uuid PRIMARY KEY,
    -- The client's Idempotency-Key. UNIQUE is what makes retries safe:
    -- the database itself refuses a second payment with the same key,
    -- even if two requests race each other.
    idempotency_key  text   NOT NULL UNIQUE,
    -- sha256 of the request body, to detect "same key, different body".
    request_hash     text   NOT NULL,
    payer            text   NOT NULL,
    payee            text   NOT NULL,
    amount_minor     bigint NOT NULL CHECK (amount_minor > 0),
    currency         text   NOT NULL DEFAULT 'KES',
    status           text   NOT NULL DEFAULT 'ACCEPTED'
                     CHECK (status IN ('ACCEPTED', 'SETTLED', 'FAILED')),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

-- Transactional outbox: written in the SAME transaction as the payment.
-- A relay publishes unpublished rows to NATS and then sets published_at.
CREATE TABLE outbox (
    id            uuid PRIMARY KEY,          -- becomes the NATS Msg-Id (dedupe)
    aggregate_id  uuid NOT NULL,             -- the payment this event is about
    subject       text NOT NULL,             -- e.g. 'payments.accepted'
    payload       jsonb NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    published_at  timestamptz
);

-- Partial index: the relay only ever looks for unpublished rows,
-- so index just those. Stays tiny even with millions of published rows.
CREATE INDEX outbox_unpublished_idx ON outbox (created_at) WHERE published_at IS NULL;
