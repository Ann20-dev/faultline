"""Ledger business logic. Pure database work: no NATS here, so it is easy to test.

Life of a payment in the ledger:
  RESERVE  payer -> suspense      (on payments.accepted, if the payer has the money)
  SETTLE   suspense -> payee      (on payments.settled: provider said SUCCESS)
  REVERSE  suspense -> payer      (on payments.failed: provider said FAILED)
"""

import uuid
from enum import StrEnum

import asyncpg

from faultline_common.events import SUBJECT_REJECTED, SUBJECT_RESERVED
from faultline_common.outbox import add_event

SUSPENSE = "system:suspense"
FLOAT = "system:float"


class Outcome(StrEnum):
    RESERVED = "RESERVED"
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"
    SETTLED = "SETTLED"
    REVERSED = "REVERSED"
    NOTHING_TO_REVERSE = "NOTHING_TO_REVERSE"  # failed before any money moved
    NOT_RESERVED = "NOT_RESERVED"  # settle without reserve: should never happen
    CONFLICT = "CONFLICT"  # settle AND reverse for one payment: should never happen
    DUPLICATE_EVENT = "DUPLICATE_EVENT"  # same event delivered again (layer 1)
    DUPLICATE_STEP = "DUPLICATE_STEP"  # different event, same payment step (layer 2)


def account_kind(account_id: str) -> str:
    return "MERCHANT" if account_id.startswith("merchant:") else "CUSTOMER"


async def ensure_account(conn: asyncpg.Connection, account_id: str) -> None:
    await conn.execute(
        "INSERT INTO accounts (id, kind) VALUES ($1, $2) ON CONFLICT (id) DO NOTHING",
        account_id,
        account_kind(account_id),
    )


async def balance(conn: asyncpg.Connection, account_id: str) -> int:
    return await conn.fetchval(
        "SELECT COALESCE(SUM(amount_minor), 0) FROM entries WHERE account_id = $1", account_id
    )


async def post(
    conn: asyncpg.Connection,
    step: str,
    payment_id: uuid.UUID | None,
    legs: list[tuple[str, int]],
) -> uuid.UUID | None:
    """Post one balanced ledger transaction. Returns None if this step was already posted.

    legs: [(account_id, amount_minor), ...]. The database rejects it at COMMIT
    if the legs don't sum to 0, even if this Python check were removed.
    """
    assert sum(amount for _, amount in legs) == 0, "unbalanced legs"
    tx_id = uuid.uuid4()
    inserted = await conn.fetchval(
        "INSERT INTO ledger_transactions (id, payment_id, step) VALUES ($1, $2, $3)"
        " ON CONFLICT (payment_id, step) DO NOTHING RETURNING id",
        tx_id,
        payment_id,
        step,
    )
    if inserted is None:
        return None
    await conn.executemany(
        "INSERT INTO entries (transaction_id, account_id, amount_minor) VALUES ($1, $2, $3)",
        [(tx_id, account, amount) for account, amount in legs],
    )
    return tx_id


async def claim_event(
    conn: asyncpg.Connection, event_id: uuid.UUID, payment_id: uuid.UUID, subject: str
) -> bool:
    """Inbox (dedupe layer 1). True the first time we see this event id, False after."""
    return (
        await conn.fetchval(
            "INSERT INTO processed_events (event_id, payment_id, subject, outcome)"
            " VALUES ($1, $2, $3, 'PENDING') ON CONFLICT (event_id) DO NOTHING RETURNING true",
            event_id,
            payment_id,
            subject,
        )
        is not None
    )


async def record_outcome(conn: asyncpg.Connection, event_id: uuid.UUID, outcome: Outcome) -> None:
    await conn.execute(
        "UPDATE processed_events SET outcome = $2 WHERE event_id = $1", event_id, outcome
    )


async def reserved_amount(conn: asyncpg.Connection, payment_id: uuid.UUID) -> int | None:
    """What the ledger itself holds in suspense for this payment. We trust our own
    books for the amount, not the number inside someone else's event."""
    return await conn.fetchval(
        "SELECT e.amount_minor FROM entries e JOIN ledger_transactions t ON t.id = e.transaction_id"
        " WHERE t.payment_id = $1 AND t.step = 'RESERVE' AND e.account_id = $2",
        payment_id,
        SUSPENSE,
    )


async def step_posted(conn: asyncpg.Connection, payment_id: uuid.UUID, step: str) -> bool:
    return bool(
        await conn.fetchval(
            "SELECT 1 FROM ledger_transactions WHERE payment_id = $1 AND step = $2",
            payment_id,
            step,
        )
    )


async def fund_wallet(pool: asyncpg.Pool, account_id: str, amount_minor: int) -> None:
    """Mint fake money into a wallet (demo/test setup), from the float account."""
    async with pool.acquire() as conn, conn.transaction():
        await ensure_account(conn, account_id)
        await post(conn, "FUND", None, [(FLOAT, -amount_minor), (account_id, amount_minor)])


async def handle_payment_accepted(pool: asyncpg.Pool, event_id: uuid.UUID, event: dict) -> Outcome:
    """Reserve the payer's money: payer -> suspense. Safe to call any number of times."""
    payment_id = uuid.UUID(event["payment_id"])
    payer, amount = event["payer"], int(event["amount_minor"])

    async with pool.acquire() as conn, conn.transaction():
        if not await claim_event(conn, event_id, payment_id, "payments.accepted"):
            return Outcome.DUPLICATE_EVENT

        await ensure_account(conn, payer)
        # Lock the payer's account row. Two payments from the same wallet now
        # take turns, so both can't see "enough money" and overdraw it.
        await conn.execute("SELECT 1 FROM accounts WHERE id = $1 FOR UPDATE", payer)

        # Layer 2: was this payment already decided under a DIFFERENT event id?
        # (Checked after the lock, so two such events can't both pass.)
        decided = await conn.fetchval(
            "SELECT 1 FROM processed_events"
            " WHERE payment_id = $1 AND subject = 'payments.accepted' AND event_id <> $2",
            payment_id,
            event_id,
        )
        if decided:
            outcome = Outcome.DUPLICATE_STEP
        elif await balance(conn, payer) < amount:
            outcome = Outcome.INSUFFICIENT_FUNDS
            await add_event(
                conn,
                payment_id,
                SUBJECT_REJECTED,
                {"payment_id": str(payment_id), "reason": "INSUFFICIENT_FUNDS"},
            )
        elif await post(conn, "RESERVE", payment_id, [(payer, -amount), (SUSPENSE, amount)]):
            outcome = Outcome.RESERVED
            await add_event(conn, payment_id, SUBJECT_RESERVED, event)
        else:  # the DB's UNIQUE(payment_id, step): the last line of defence
            outcome = Outcome.DUPLICATE_STEP

        await record_outcome(conn, event_id, outcome)
        return outcome


async def handle_payment_settled(pool: asyncpg.Pool, event_id: uuid.UUID, event: dict) -> Outcome:
    """Provider confirmed: suspense -> payee."""
    payment_id, payee = uuid.UUID(event["payment_id"]), event["payee"]
    async with pool.acquire() as conn, conn.transaction():
        if not await claim_event(conn, event_id, payment_id, "payments.settled"):
            return Outcome.DUPLICATE_EVENT
        amount = await reserved_amount(conn, payment_id)
        if amount is None:
            outcome = Outcome.NOT_RESERVED
        elif await step_posted(conn, payment_id, "REVERSE"):
            outcome = Outcome.CONFLICT
        else:
            await ensure_account(conn, payee)
            posted = await post(conn, "SETTLE", payment_id, [(SUSPENSE, -amount), (payee, amount)])
            outcome = Outcome.SETTLED if posted else Outcome.DUPLICATE_STEP
        await record_outcome(conn, event_id, outcome)
        return outcome


async def handle_payment_failed(pool: asyncpg.Pool, event_id: uuid.UUID, event: dict) -> Outcome:
    """Provider declined (or we never charged): give any reserved money back."""
    payment_id, payer = uuid.UUID(event["payment_id"]), event["payer"]
    async with pool.acquire() as conn, conn.transaction():
        if not await claim_event(conn, event_id, payment_id, "payments.failed"):
            return Outcome.DUPLICATE_EVENT
        amount = await reserved_amount(conn, payment_id)
        if amount is None:
            outcome = Outcome.NOTHING_TO_REVERSE  # e.g. insufficient funds: nothing moved
        elif await step_posted(conn, payment_id, "SETTLE"):
            outcome = Outcome.CONFLICT
        else:
            posted = await post(conn, "REVERSE", payment_id, [(SUSPENSE, -amount), (payer, amount)])
            outcome = Outcome.REVERSED if posted else Outcome.DUPLICATE_STEP
        await record_outcome(conn, event_id, outcome)
        return outcome
