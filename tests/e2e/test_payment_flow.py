"""End to end: every service's real code, real Postgres, real NATS, real provider-sim.

  HTTP -> payments-api -> outbox -> relay -> JetStream -> ledger-worker (RESERVE)
       -> ledger outbox -> relay -> processor -> provider-sim -> signed callback
       -> payments-api (SETTLED/FAILED) -> outbox -> ledger-worker (SETTLE/REVERSE)

The background loops are replaced by `pump()`, which runs one round of every
loop at a time, so each scenario is deterministic and fast.
"""

import asyncio
import os
import uuid

import httpx
import nats
import pytest
from asgi_lifespan import LifespanManager

from faultline_common.consumer import durable_pull, process_batch
from faultline_common.db import create_pool, migrate
from faultline_common.events import STREAM, ensure_stream
from faultline_common.outbox import jetstream_publisher, relay_once
from faultline_common.signing import HEADER
from ledger_worker import worker as ledger_worker
from ledger_worker.ledger import SUSPENSE, fund_wallet
from payments_api import processor
from payments_api.main import app as payments_app
from payments_api.provider import ProviderClient
from provider_sim.main import create_app as create_provider

ALICE, DUKA = "wallet:e2e-alice", "wallet:e2e-duka"
FAST = {"min_delay_ms": 0, "max_delay_ms": 20}


class System:
    """Handles to every part of the running system, plus helpers."""

    async def pay(self, amount: int, retries: int = 1) -> str:
        key = f"e2e-{uuid.uuid4()}"
        body = {"payer": ALICE, "payee": DUKA, "amount_minor": amount}
        for _ in range(retries):  # the phone retrying
            r = await self.client.post("/payments", json=body, headers={"Idempotency-Key": key})
            assert r.status_code == 202
        return r.json()["payment_id"]

    async def status(self, payment_id: str) -> str:
        return (await self.client.get(f"/payments/{payment_id}")).json()["status"]

    async def configure_provider(self, **cfg) -> None:
        await self.provider_http.put("/admin/config", json={**FAST, **cfg})

    async def pump(self, until, timeout_s: float = 15.0) -> None:
        """Run every loop once, repeatedly, until `until()` is true."""
        log = processor.log
        deadline = asyncio.get_running_loop().time() + timeout_s
        while asyncio.get_running_loop().time() < deadline:
            await relay_once(self.payments_db, self.publish)
            await relay_once(self.ledger_db, self.publish)
            await process_batch(self.ledger_sub, self.ledger_handler, log, wait_s=0.1)
            await process_batch(self.processor_sub, self.processor_handler, log, wait_s=0.1)
            if await until():
                return
            await asyncio.sleep(0.05)
        raise AssertionError("system did not reach the expected state in time")

    async def final(self, payment_id: str):
        async def check():
            return await self.status(payment_id) in ("SETTLED", "FAILED")

        await self.pump(check)
        return await self.status(payment_id)

    async def bal(self, account: str) -> int:
        return await self.ledger_db.fetchval(
            "SELECT COALESCE(SUM(amount_minor), 0) FROM entries WHERE account_id = $1", account
        )

    async def assert_core_promise(self) -> None:
        assert (
            await self.ledger_db.fetchval("SELECT COALESCE(SUM(amount_minor), 0) FROM entries") == 0
        )
        assert await self.bal(SUSPENSE) == 0  # nothing stuck in flight


@pytest.fixture
async def system(monkeypatch):
    if "LEDGER_DATABASE_URL" not in os.environ:
        pytest.skip("run via `make test`")
    monkeypatch.setenv("PROVIDER_CALLBACK_SECRET", os.environ["PAYMENTS_PROVIDER_SECRET"])
    s = System()

    nc = await nats.connect(os.environ.get("PAYMENTS_NATS_URL", "nats://127.0.0.1:54222"))
    js = nc.jetstream()
    await ensure_stream(js)
    await js.purge_stream(STREAM)
    for durable in (ledger_worker.DURABLE, processor.DURABLE):
        try:
            await js.delete_consumer(STREAM, durable)
        except nats.js.errors.NotFoundError:
            pass
    s.publish = jetstream_publisher(js)

    s.ledger_db = await create_pool(os.environ["LEDGER_DATABASE_URL"])
    await migrate(s.ledger_db, "ledger_worker.migrations")
    await s.ledger_db.execute("TRUNCATE entries, ledger_transactions, processed_events, outbox")
    await s.ledger_db.execute("DELETE FROM accounts WHERE kind <> 'SYSTEM'")
    await fund_wallet(s.ledger_db, ALICE, 1_000)

    async def deliver_callback(url, body, signature):  # provider -> payments-api
        r = await s.client.post("/callbacks/provider", content=body, headers={HEADER: signature})
        return r.status_code

    provider_app = create_provider(send_callback=deliver_callback)
    async with LifespanManager(payments_app), LifespanManager(provider_app):
        s.payments_db = payments_app.state.pool
        await s.payments_db.execute("TRUNCATE payments, outbox")
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(payments_app), base_url="http://test"
            ) as s.client,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(provider_app), base_url="http://provider"
            ) as s.provider_http,
        ):
            await s.configure_provider()
            s.provider = ProviderClient(s.provider_http, "http://test/callbacks/provider")
            s.ledger_sub = await durable_pull(js, ledger_worker.DURABLE, ledger_worker.SUBJECTS)
            s.processor_sub = await durable_pull(js, processor.DURABLE, processor.SUBJECTS)
            s.ledger_handler = ledger_worker.make_handler(s.ledger_db)
            s.processor_handler = processor.make_handler(s.payments_db, s.provider)
            yield s
    await s.ledger_db.close()
    await nc.close()


async def test_happy_path_despite_retries_resends_and_duplicate_callbacks(system):
    await system.configure_provider(duplicate_callback_rate=1.0)
    pid = await system.pay(700, retries=3)

    assert await system.final(pid) == "SETTLED"
    await system.pump(lambda: _settled(system))  # let the ledger catch up
    assert await system.bal(ALICE) == 300
    assert await system.bal(DUKA) == 700  # paid once, despite 2 callbacks
    await system.assert_core_promise()


async def test_provider_declines_payer_is_refunded(system):
    await system.configure_provider(decline_rate=1.0)
    pid = await system.pay(700)

    assert await system.final(pid) == "FAILED"
    await system.pump(lambda: _reversed(system))
    assert await system.bal(ALICE) == 1_000
    assert await system.bal(DUKA) == 0
    await system.assert_core_promise()


async def test_insufficient_funds_fails_and_moves_nothing(system):
    pid = await system.pay(5_000)

    assert await system.final(pid) == "FAILED"
    assert await system.bal(ALICE) == 1_000
    await system.assert_core_promise()


async def test_lost_callback_is_recovered_by_sweeper(system):
    await system.configure_provider(lost_callback_rate=1.0)
    pid = await system.pay(700)

    async def processing():
        return await system.status(pid) == "PROCESSING"

    await system.pump(processing)
    await asyncio.sleep(0.1)  # provider completes; its callback is "lost"
    assert await system.status(pid) == "PROCESSING"

    await processor.sweep_once(system.payments_db, system.provider, older_than_s=0)
    assert await system.final(pid) == "SETTLED"
    await system.pump(lambda: _settled(system))
    assert await system.bal(DUKA) == 700
    await system.assert_core_promise()


async def test_provider_outage_then_recovery(system):
    await system.configure_provider(outage=True)
    pid = await system.pay(700)

    async def processing():
        return await system.status(pid) == "PROCESSING"

    await system.pump(processing)  # charge attempts fail -> nak -> NATS retries later
    await asyncio.sleep(1.5)
    assert await system.status(pid) == "PROCESSING"

    await system.configure_provider(outage=False)  # provider is back
    assert await system.final(pid) == "SETTLED"  # a redelivery succeeds
    await system.pump(lambda: _settled(system))
    await system.assert_core_promise()


async def _settled(system) -> bool:
    return await system.bal(SUSPENSE) == 0 and await system.bal(DUKA) > 0


async def _reversed(system) -> bool:
    return await system.bal(SUSPENSE) == 0 and await system.bal(ALICE) == 1_000
