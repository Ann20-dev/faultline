"""Accepting a payment: the most important function in FaultLine.

Contract:
  accept_payment(pool, key, req) -> (status_code, response_body, replayed)

  * New key: in ONE database transaction, insert the payment (status
    ACCEPTED) and an outbox row (subject 'payments.accepted').
    Return (202, body, False).
  * Same key, same request: create nothing. Return the ORIGINAL
    (202, body, True).
  * Same key, different request: create nothing.
    Return (409, {"error": "..."}, False).
  * 10 concurrent requests with the same key create exactly 1 payment
    and 1 outbox row, and none of them crashes with a 500.

response_body must be exactly what payment_body() returns.

Tools you have:
  async with pool.acquire() as conn:
      async with conn.transaction():
          row = await conn.fetchrow("... RETURNING id", arg1, arg2)  # None if no row
          await conn.execute("INSERT ...", arg1)
  uuid.uuid4() for new ids. req.fingerprint() for request_hash.
  The outbox payload can be json.dumps(payment_body(...)); asyncpg takes
  JSON text for jsonb columns if you write the placeholder as $1::jsonb.

"""

import uuid

import asyncpg

from faultline_common.events import SUBJECT_ACCEPTED
from faultline_common.outbox import add_event
from payments_api.models import PaymentRequest


def payment_body(payment_id: uuid.UUID, req: PaymentRequest, status: str = "ACCEPTED") -> dict:
    return {
        "payment_id": str(payment_id),
        "status": status,
        "payer": req.payer,
        "payee": req.payee,
        "amount_minor": req.amount_minor,
        "currency": req.currency,
    }


async def accept_payment(
    pool: asyncpg.Pool, key: str, req: PaymentRequest, *, ledger_skew: int = 0
) -> tuple[int, dict, bool]:
    """ledger_skew: chaos hook only (Settings.inject_fault == "ledger"); normally 0."""
    payment_id = uuid.uuid4()
    request_hash = req.fingerprint()

    async with pool.acquire() as conn:
        async with conn.transaction():
            # 1. Try to claim the key. The UNIQUE constraint decides who wins;
            #    losers wait for the winner to commit, then get no row back.
            row = await conn.fetchrow(
                """
                INSERT INTO payments
                    (id, idempotency_key, request_hash, payer, payee, amount_minor, currency)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING id
                """,
                payment_id,
                key,
                request_hash,
                req.payer,
                req.payee,
                req.amount_minor,
                req.currency,
            )
            if row is not None:
                # 2. We won. Write the event in the SAME transaction: both rows
                #    commit together or neither does. That is the outbox pattern.
                body = payment_body(payment_id, req)
                event = {**body, "amount_minor": req.amount_minor + ledger_skew}
                await add_event(conn, payment_id, SUBJECT_ACCEPTED, event)
                return 202, body, False  # leaving the block commits

        # 3. Someone else owns this key. Their row is committed (we waited for it).
        existing = await conn.fetchrow(
            "SELECT id, request_hash FROM payments WHERE idempotency_key = $1", key
        )

    if existing["request_hash"] != request_hash:
        return 409, {"error": "Idempotency-Key was already used with a different request"}, False
    # Same request: replay the original response. Use the STORED id, not our unused new one.
    return 202, payment_body(existing["id"], req), True
