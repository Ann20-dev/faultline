"""The payment state machine.

Idempotency here comes from CONDITIONAL TRANSITIONS, not from a dedupe table:
`UPDATE ... WHERE status IN (allowed previous states)` can succeed only once.
A duplicate callback finds the payment already final, changes nothing, and
emits nothing.
"""

import logging
import uuid
from enum import StrEnum

import asyncpg

from faultline_common.events import SUBJECT_FAILED, SUBJECT_SETTLED
from faultline_common.outbox import add_event
from payments_api.observability import SETTLE_SECONDS

log = logging.getLogger("payments.lifecycle")

PROVIDER_STATUS = {"SUCCESS": "SETTLED", "FAILED": "FAILED"}
FINAL = {"SETTLED", "FAILED"}


class Result(StrEnum):
    APPLIED = "APPLIED"
    DUPLICATE = "DUPLICATE"  # already in that final state: fine, nothing to do
    CONFLICT = "CONFLICT"  # already in the OTHER final state: an anomaly, alert on it
    UNKNOWN_PAYMENT = "UNKNOWN_PAYMENT"


async def mark_processing(pool: asyncpg.Pool, payment_id: uuid.UUID) -> str | None:
    """ACCEPTED -> PROCESSING. Returns the payment's status afterwards (None if unknown)."""
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE payments SET status = 'PROCESSING', updated_at = now()"
            " WHERE id = $1 AND status = 'ACCEPTED'",
            payment_id,
        )
        return await conn.fetchval("SELECT status FROM payments WHERE id = $1", payment_id)


async def finalize(
    pool: asyncpg.Pool,
    payment_id: uuid.UUID,
    status: str,
    provider_ref: str | None = None,
    reason: str | None = None,
) -> Result:
    """Move a payment to SETTLED or FAILED exactly once, and tell the ledger."""
    assert status in FINAL
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            UPDATE payments
            SET status = $2, provider_ref = COALESCE($3, provider_ref),
                failure_reason = $4, updated_at = now()
            WHERE id = $1 AND status IN ('ACCEPTED', 'PROCESSING')
            RETURNING id, payer, payee, amount_minor, currency,
                      EXTRACT(EPOCH FROM now() - created_at) AS age_s
            """,
            payment_id,
            status,
            provider_ref,
            reason,
        )
        if row is not None:
            subject = SUBJECT_SETTLED if status == "SETTLED" else SUBJECT_FAILED
            payload = {
                "payment_id": str(row["id"]),
                "status": status,
                "payer": row["payer"],
                "payee": row["payee"],
                "amount_minor": row["amount_minor"],
                "currency": row["currency"],
            }
            await add_event(conn, payment_id, subject, payload)
            SETTLE_SECONDS.labels(status).observe(float(row["age_s"]))
            return Result.APPLIED

        current = await conn.fetchval("SELECT status FROM payments WHERE id = $1", payment_id)
    if current is None:
        return Result.UNKNOWN_PAYMENT
    if current == status:
        return Result.DUPLICATE
    log.error(f"payment {payment_id}: provider says {status} but we have {current}")
    return Result.CONFLICT
