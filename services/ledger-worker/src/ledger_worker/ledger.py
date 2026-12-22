"""Ledger business logic. Pure database work: no NATS here, so it is easy to test."""

import uuid
from enum import StrEnum

import asyncpg

SUSPENSE = "system:suspense"
FLOAT = "system:float"


class Outcome(StrEnum):
    RESERVED = "RESERVED"
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"
    DUPLICATE_EVENT = "DUPLICATE_EVENT"  # same event delivered again (layer 1)
    DUPLICATE_STEP = "DUPLICATE_STEP"  # different event, same payment step (layer 2)


async def ensure_account(conn: asyncpg.Connection, account_id: str, kind: str = "CUSTOMER"):
    await conn.execute(
        "INSERT INTO accounts (id, kind) VALUES ($1, $2) ON CONFLICT (id) DO NOTHING",
        account_id,
        kind,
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
        # Layer 1 (inbox): have we seen this exact event before?
        first_time = await conn.fetchval(
            "INSERT INTO processed_events (event_id, payment_id, subject, outcome)"
            " VALUES ($1, $2, 'payments.accepted', 'PENDING')"
            " ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
            event_id,
            payment_id,
        )
        if first_time is None:
            return Outcome.DUPLICATE_EVENT

        await ensure_account(conn, payer)
        # Lock the payer's account row. Two payments from the same wallet now
        # take turns, so both can't see "enough money" and overdraw it.
        await conn.execute("SELECT 1 FROM accounts WHERE id = $1 FOR UPDATE", payer)

        if await balance(conn, payer) < amount:
            outcome = Outcome.INSUFFICIENT_FUNDS
        elif await post(conn, "RESERVE", payment_id, [(payer, -amount), (SUSPENSE, amount)]):
            outcome = Outcome.RESERVED
        else:  # Layer 2: this payment was already reserved via a different event
            outcome = Outcome.DUPLICATE_STEP

        await conn.execute(
            "UPDATE processed_events SET outcome = $2 WHERE event_id = $1", event_id, outcome
        )
        return outcome
