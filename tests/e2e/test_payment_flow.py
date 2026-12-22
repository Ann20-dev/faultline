"""End to end: the core promise under provider chaos. See harness.py for the setup."""

import asyncio

from harness import ALICE, DUKA, reversed_, settled

from payments_api import processor


async def test_happy_path_despite_retries_resends_and_duplicate_callbacks(system):
    await system.configure_provider(duplicate_callback_rate=1.0)
    pid = await system.pay(700, retries=3)

    assert await system.final(pid) == "SETTLED"
    await system.pump(lambda: settled(system))  # let the ledger catch up
    assert await system.bal(ALICE) == 300
    assert await system.bal(DUKA) == 700  # paid once, despite 2 callbacks
    await system.assert_core_promise()


async def test_provider_declines_payer_is_refunded(system):
    await system.configure_provider(decline_rate=1.0)
    pid = await system.pay(700)

    assert await system.final(pid) == "FAILED"
    await system.pump(lambda: reversed_(system))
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
    await system.pump(lambda: settled(system))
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
    await system.pump(lambda: settled(system))
    await system.assert_core_promise()
