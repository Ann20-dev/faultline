"""Accepting a payment: the most important function in FaultLine.

YOUR TASK (Phase 1, step 2). Make tests/test_accept_payment.py pass.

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

Ask me for a hint any time. There are three, getting more specific.
"""

import uuid

import asyncpg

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
    pool: asyncpg.Pool, key: str, req: PaymentRequest
) -> tuple[int, dict, bool]:
    raise NotImplementedError("Your turn! See the docstring at the top of this file.")
