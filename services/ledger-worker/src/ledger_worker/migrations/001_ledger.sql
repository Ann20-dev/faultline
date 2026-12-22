-- Double-entry ledger. Rules enforced BY THE DATABASE, not just by our code:
--   1. Every ledger transaction's entries sum to exactly 0 (money is only moved).
--   2. Entries are append-only: no UPDATE, no DELETE. Mistakes are fixed by
--      posting a new, reversing transaction, like real accounting.
--   3. Each step of a payment (RESERVE, SETTLE, ...) can be posted only once.
-- Sign convention: + money into an account, - money out of it.
-- An account's balance = SUM(amount_minor) of its entries.

CREATE TABLE accounts (
    id          text PRIMARY KEY,              -- 'wallet:alice', 'system:suspense'
    kind        text NOT NULL CHECK (kind IN ('CUSTOMER', 'MERCHANT', 'SYSTEM')),
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- System accounts. 'float' is where fake money is minted from (it goes
-- negative: that's the total money we've put into wallets). 'suspense' holds
-- money in flight between "reserved" and "settled".
INSERT INTO accounts (id, kind) VALUES ('system:float', 'SYSTEM'), ('system:suspense', 'SYSTEM');

CREATE TABLE ledger_transactions (
    id          uuid PRIMARY KEY,
    payment_id  uuid,                          -- NULL for FUND (wallet top-ups)
    step        text NOT NULL CHECK (step IN ('FUND', 'RESERVE', 'SETTLE', 'REVERSE')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (payment_id, step)                  -- rule 3: a step posts once
);

CREATE TABLE entries (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id  uuid   NOT NULL REFERENCES ledger_transactions (id),
    account_id      text   NOT NULL REFERENCES accounts (id),
    amount_minor    bigint NOT NULL CHECK (amount_minor <> 0),
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX entries_account_idx ON entries (account_id);
CREATE INDEX entries_transaction_idx ON entries (transaction_id);

-- Rule 1. A CONSTRAINT TRIGGER that is DEFERRED runs at COMMIT, not per row.
-- That matters: we insert the -500 row, then the +500 row. Checked after the
-- first row alone, the sum would be -500 and fail. Checked at commit, it's 0.
CREATE FUNCTION ledger_assert_balanced() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT SUM(amount_minor) FROM entries WHERE transaction_id = NEW.transaction_id) <> 0 THEN
        RAISE EXCEPTION 'ledger transaction % does not balance', NEW.transaction_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER entries_must_balance
    AFTER INSERT ON entries
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledger_assert_balanced();

-- Rule 2.
CREATE FUNCTION ledger_forbid_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger entries are append-only (% refused)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER entries_append_only
    BEFORE UPDATE OR DELETE ON entries
    FOR EACH ROW EXECUTE FUNCTION ledger_forbid_change();

-- Inbox: every event we have processed, keyed by its id (the NATS Msg-Id).
-- A redelivered event finds its row here and is skipped.
CREATE TABLE processed_events (
    event_id      uuid PRIMARY KEY,
    payment_id    uuid NOT NULL,
    subject       text NOT NULL,
    outcome       text NOT NULL,
    processed_at  timestamptz NOT NULL DEFAULT now()
);
