"""The spec for accept_payment. These tests ARE the core promise, part 1 & 2."""

import asyncio
import uuid

BODY = {"payer": "wallet:alice", "payee": "wallet:duka", "amount_minor": 50_000}


def new_key() -> str:
    return f"test-{uuid.uuid4()}"


async def counts(db) -> tuple[int, int]:
    return (
        await db.fetchval("SELECT count(*) FROM payments"),
        await db.fetchval("SELECT count(*) FROM outbox"),
    )


async def test_new_payment_is_accepted_with_outbox_event(client, db):
    r = await client.post("/payments", json=BODY, headers={"Idempotency-Key": new_key()})

    assert r.status_code == 202
    assert r.json()["status"] == "ACCEPTED"
    assert "Idempotent-Replayed" not in r.headers
    assert await counts(db) == (1, 1)

    event = await db.fetchrow("SELECT subject, aggregate_id::text AS pid FROM outbox")
    assert event["subject"] == "payments.accepted"
    assert event["pid"] == r.json()["payment_id"]


async def test_retry_with_same_key_returns_original_and_creates_nothing(client, db):
    key = new_key()
    first = await client.post("/payments", json=BODY, headers={"Idempotency-Key": key})
    retry = await client.post("/payments", json=BODY, headers={"Idempotency-Key": key})

    assert retry.status_code == 202
    assert retry.json() == first.json()  # same payment_id, same everything
    assert retry.headers["Idempotent-Replayed"] == "true"
    assert await counts(db) == (1, 1)


async def test_same_key_different_body_is_rejected(client, db):
    key = new_key()
    await client.post("/payments", json=BODY, headers={"Idempotency-Key": key})
    other = {**BODY, "amount_minor": 90_000}
    r = await client.post("/payments", json=other, headers={"Idempotency-Key": key})

    assert r.status_code == 409
    assert await counts(db) == (1, 1)


async def test_concurrent_duplicates_create_exactly_one_payment(client, db):
    """The phone retried 10 times *at the same moment*. This is the race test."""
    key = new_key()
    responses = await asyncio.gather(
        *[client.post("/payments", json=BODY, headers={"Idempotency-Key": key}) for _ in range(10)]
    )

    assert {r.status_code for r in responses} == {202}  # nobody got a 500
    assert len({r.json()["payment_id"] for r in responses}) == 1
    assert await counts(db) == (1, 1)


async def test_different_keys_are_different_payments(client, db):
    for _ in range(3):
        await client.post("/payments", json=BODY, headers={"Idempotency-Key": new_key()})
    assert await counts(db) == (3, 3)


async def test_invalid_amount_is_rejected_before_touching_db(client, db):
    r = await client.post(
        "/payments", json={**BODY, "amount_minor": -5}, headers={"Idempotency-Key": new_key()}
    )
    assert r.status_code == 422
    assert await counts(db) == (0, 0)
