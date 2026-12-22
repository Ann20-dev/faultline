-- Payment lifecycle:
--   ACCEPTED -> PROCESSING -> SETTLED | FAILED
--   ACCEPTED -> FAILED                (insufficient funds)
-- SETTLED and FAILED are final: nothing ever moves a payment out of them.
ALTER TABLE payments DROP CONSTRAINT payments_status_check;
ALTER TABLE payments ADD CONSTRAINT payments_status_check
    CHECK (status IN ('ACCEPTED', 'PROCESSING', 'SETTLED', 'FAILED'));

ALTER TABLE payments
    ADD COLUMN provider_ref   text,
    ADD COLUMN failure_reason text;

-- For the sweeper: "PROCESSING for too long" must be a cheap query.
CREATE INDEX payments_processing_idx ON payments (updated_at) WHERE status = 'PROCESSING';
