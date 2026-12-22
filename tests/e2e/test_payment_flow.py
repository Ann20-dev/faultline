"""End to end: HTTP -> payments DB + outbox -> relay -> JetStream -> ledger-worker -> ledger.

Uses the real code paths and real Postgres + NATS (no mocks), just driven
step by step instead of by background loops, so the test is deterministic.
"""

import os
import uuid

import httpx
import nats
import pytest
from asgi_lifespan import LifespanManager

from faultline_common.db import create_pool, migrate
from faultline_common.events import STREAM, ensure_stream
from ledger_worker.ledger import SUSPENSE, fund_wallet
from ledger_worker.worker import DURABLE, process_batch, subscribe
from payments_api.main import app
from payments_api.relay import jetstream_publisher, relay_once

BODY = {"payer": "wallet:e2e-alice", "payee": "wallet:duka", "amount_minor": 700}


@pytest.fixture
async def env():
    if "LEDGER_DATABASE_URL" not in os.environ:
        pytest.skip("run via `make test`")
    nc = await nats.connect(os.environ.get("PAYMENTS_NATS_URL", "nats://127.0.0.1:54222"))
    js = nc.jetstream()
    await ensure_stream(js)
    await js.purge_stream(STREAM)
    try:
        await js.delete_consumer(STREAM, DURABLE)  # start the consumer from a clean slate
    except nats.js.errors.NotFoundError:
        pass

    ledger = await create_pool(os.environ["LEDGER_DATABASE_URL"])
    await migrate(ledger, "ledger_worker.migrations")
    await ledger.execute("TRUNCATE entries, ledger_transactions, processed_events")
    await ledger.execute("DELETE FROM accounts WHERE kind <> 'SYSTEM'")

    async with LifespanManager(app):
        await app.state.pool.execute("TRUNCATE payments, outbox")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, app.state.pool, js, ledger
    await ledger.close()
    await nc.close()


async def test_one_payment_end_to_end(env):
    client, payments_db, js, ledger = env
    await fund_wallet(ledger, BODY["payer"], 1_000)
    sub = await subscribe(js)

    # The phone sends the payment, and retries it (same key).
    key = f"e2e-{uuid.uuid4()}"
    for _ in range(3):
        r = await client.post("/payments", json=BODY, headers={"Idempotency-Key": key})
        assert r.status_code == 202

    # The relay ships the event, then "crashes before commit" and ships it again.
    await relay_once(payments_db, jetstream_publisher(js))
    await payments_db.execute("UPDATE outbox SET published_at = NULL")
    await relay_once(payments_db, jetstream_publisher(js))

    # The ledger-worker consumes whatever arrived.
    assert await process_batch(sub, ledger) == 1  # JetStream deduped the re-send

    payer = await ledger.fetchval(
        "SELECT SUM(amount_minor) FROM entries WHERE account_id = $1", BODY["payer"]
    )
    suspense = await ledger.fetchval(
        "SELECT SUM(amount_minor) FROM entries WHERE account_id = $1", SUSPENSE
    )
    assert (payer, suspense) == (300, 700)  # reserved exactly once
    assert await ledger.fetchval("SELECT SUM(amount_minor) FROM entries") == 0  # balanced
