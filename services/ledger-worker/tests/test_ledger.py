"""The ledger half of the core promise: never twice, always balanced."""

import asyncio
import uuid

import asyncpg
import pytest

from ledger_worker.ledger import (
    SUSPENSE,
    Outcome,
    fund_wallet,
    handle_payment_accepted,
    handle_payment_failed,
    handle_payment_settled,
)


def accepted(payer="wallet:alice", amount=500) -> dict:
    return {
        "payment_id": str(uuid.uuid4()),
        "payer": payer,
        "payee": "wallet:duka",
        "amount_minor": amount,
        "currency": "KES",
        "status": "ACCEPTED",
    }


async def bal(pool, account) -> int:
    return await pool.fetchval(
        "SELECT COALESCE(SUM(amount_minor), 0) FROM entries WHERE account_id = $1", account
    )


async def total(pool) -> int:
    """Sum of every entry ever written. Must ALWAYS be 0."""
    return await pool.fetchval("SELECT COALESCE(SUM(amount_minor), 0) FROM entries")


async def test_reserve_moves_money_to_suspense(ledger):
    await fund_wallet(ledger, "wallet:alice", 1_000)

    outcome = await handle_payment_accepted(ledger, uuid.uuid4(), accepted(amount=500))

    assert outcome == Outcome.RESERVED
    assert await bal(ledger, "wallet:alice") == 500
    assert await bal(ledger, SUSPENSE) == 500
    assert await total(ledger) == 0


async def test_redelivered_event_is_ignored(ledger):
    """Layer 1: NATS redelivers the same message (same event id)."""
    await fund_wallet(ledger, "wallet:alice", 1_000)
    event_id, event = uuid.uuid4(), accepted()

    first = await handle_payment_accepted(ledger, event_id, event)
    again = await handle_payment_accepted(ledger, event_id, event)

    assert (first, again) == (Outcome.RESERVED, Outcome.DUPLICATE_EVENT)
    assert await bal(ledger, "wallet:alice") == 500  # charged once


async def test_same_payment_under_new_event_id_is_ignored(ledger):
    """Layer 2: a different event about the same payment can't reserve it twice."""
    await fund_wallet(ledger, "wallet:alice", 1_000)
    event = accepted()

    await handle_payment_accepted(ledger, uuid.uuid4(), event)
    outcome = await handle_payment_accepted(ledger, uuid.uuid4(), event)

    assert outcome == Outcome.DUPLICATE_STEP
    assert await bal(ledger, "wallet:alice") == 500


async def test_insufficient_funds_posts_nothing(ledger):
    await fund_wallet(ledger, "wallet:alice", 100)

    outcome = await handle_payment_accepted(ledger, uuid.uuid4(), accepted(amount=500))

    assert outcome == Outcome.INSUFFICIENT_FUNDS
    assert await bal(ledger, "wallet:alice") == 100


async def test_concurrent_payments_cannot_overdraw(ledger):
    """5 payments of 300 hit a 1000 wallet at once: exactly 3 fit."""
    await fund_wallet(ledger, "wallet:alice", 1_000)

    outcomes = await asyncio.gather(
        *[handle_payment_accepted(ledger, uuid.uuid4(), accepted(amount=300)) for _ in range(5)]
    )

    assert outcomes.count(Outcome.RESERVED) == 3
    assert outcomes.count(Outcome.INSUFFICIENT_FUNDS) == 2
    assert await bal(ledger, "wallet:alice") == 100  # never negative
    assert await total(ledger) == 0


async def test_database_rejects_unbalanced_transaction(ledger):
    """Even if our Python had a bug, Postgres refuses money appearing from nowhere."""
    tx = uuid.uuid4()
    with pytest.raises(asyncpg.CheckViolationError, match="does not balance"):
        async with ledger.acquire() as conn, conn.transaction():
            await conn.execute("INSERT INTO ledger_transactions (id, step) VALUES ($1, 'FUND')", tx)
            await conn.execute(
                "INSERT INTO entries (transaction_id, account_id, amount_minor)"
                " VALUES ($1, 'system:suspense', 999)",
                tx,
            )
    assert await total(ledger) == 0  # the whole transaction rolled back


async def test_entries_are_append_only(ledger):
    await fund_wallet(ledger, "wallet:alice", 1_000)
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="append-only"):
        await ledger.execute("UPDATE entries SET amount_minor = 1")
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="append-only"):
        await ledger.execute("DELETE FROM entries")


# --- settle / reverse -----------------------------------------------------------------


async def reserved_payment(ledger, amount=500) -> dict:
    await fund_wallet(ledger, "wallet:alice", 1_000)
    event = accepted(amount=amount)
    assert await handle_payment_accepted(ledger, uuid.uuid4(), event) == Outcome.RESERVED
    return event


async def test_settle_pays_the_payee(ledger):
    event = await reserved_payment(ledger)

    assert await handle_payment_settled(ledger, uuid.uuid4(), event) == Outcome.SETTLED
    assert await bal(ledger, "wallet:duka") == 500
    assert await bal(ledger, SUSPENSE) == 0  # nothing left in flight
    assert await total(ledger) == 0


async def test_duplicate_settlement_pays_once(ledger):
    """Duplicate provider callbacks -> two settled events with different ids."""
    event = await reserved_payment(ledger)
    await handle_payment_settled(ledger, uuid.uuid4(), event)

    assert await handle_payment_settled(ledger, uuid.uuid4(), event) == Outcome.DUPLICATE_STEP
    assert await bal(ledger, "wallet:duka") == 500


async def test_failure_refunds_the_payer(ledger):
    event = await reserved_payment(ledger)

    assert await handle_payment_failed(ledger, uuid.uuid4(), event) == Outcome.REVERSED
    assert await bal(ledger, "wallet:alice") == 1_000  # whole again
    assert await bal(ledger, SUSPENSE) == 0


async def test_failure_without_reserve_moves_nothing(ledger):
    """Insufficient funds -> nothing was reserved -> nothing to give back."""
    outcome = await handle_payment_failed(ledger, uuid.uuid4(), accepted())
    assert outcome == Outcome.NOTHING_TO_REVERSE
    assert await total(ledger) == 0


async def test_cannot_both_settle_and_reverse(ledger):
    event = await reserved_payment(ledger)
    await handle_payment_settled(ledger, uuid.uuid4(), event)

    assert await handle_payment_failed(ledger, uuid.uuid4(), event) == Outcome.CONFLICT
    assert await bal(ledger, "wallet:duka") == 500  # the settlement stands


async def test_reserve_and_reject_write_outbox_events(ledger):
    await reserved_payment(ledger, amount=500)
    await handle_payment_accepted(ledger, uuid.uuid4(), accepted(amount=5_000))  # too much

    subjects = await ledger.fetch("SELECT subject FROM outbox ORDER BY created_at")
    assert [r["subject"] for r in subjects] == ["payments.reserved", "payments.rejected"]
