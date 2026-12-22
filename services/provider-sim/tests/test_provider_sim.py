import asyncio
import json
import uuid

import httpx
import pytest
from asgi_lifespan import LifespanManager

from faultline_common.signing import verify
from provider_sim.main import create_app

SECRET = "test-secret"


@pytest.fixture
async def sim(monkeypatch):
    monkeypatch.setenv("PROVIDER_CALLBACK_SECRET", SECRET)
    received: list[tuple[bytes, str]] = []

    async def capture(url, body, signature):
        received.append((body, signature))
        return 200

    app = create_app(send_callback=capture)
    async with LifespanManager(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://sim"
        ) as client:
            await client.put("/admin/config", json={"min_delay_ms": 0, "max_delay_ms": 0})
            yield client, received


def charge(payment_id=None):
    return {
        "payment_id": str(payment_id or uuid.uuid4()),
        "amount_minor": 500,
        "payer": "wallet:alice",
        "callback_url": "http://payments/callbacks/provider",
    }


async def drain():
    for _ in range(20):
        await asyncio.sleep(0.01)


async def test_charge_completes_with_signed_callback(sim):
    client, received = sim
    r = await client.post("/charges", json=charge())
    assert r.status_code == 202
    await drain()

    [(body, signature)] = received
    assert verify(SECRET, body, signature)
    assert json.loads(body)["status"] == "SUCCESS"


async def test_charge_is_idempotent_on_payment_id(sim):
    client, received = sim
    pid = uuid.uuid4()
    first = await client.post("/charges", json=charge(pid))
    again = await client.post("/charges", json=charge(pid))
    await drain()

    assert (first.status_code, again.status_code) == (202, 200)
    assert first.json()["provider_ref"] == again.json()["provider_ref"]
    assert len(received) == 1  # charged (and called back) once


async def test_outage_answers_503(sim):
    client, _ = sim
    await client.put("/admin/config", json={"outage": True})
    assert (await client.post("/charges", json=charge())).status_code == 503


async def test_duplicate_and_lost_callbacks(sim):
    client, received = sim
    await client.put(
        "/admin/config", json={"min_delay_ms": 0, "max_delay_ms": 0, "duplicate_callback_rate": 1.0}
    )
    await client.post("/charges", json=charge())
    await drain()
    assert len(received) == 2  # same callback, twice

    received.clear()
    await client.put(
        "/admin/config", json={"min_delay_ms": 0, "max_delay_ms": 0, "lost_callback_rate": 1.0}
    )
    pid = uuid.uuid4()
    await client.post("/charges", json=charge(pid))
    await drain()
    assert received == []  # never called back...
    assert (await client.get(f"/charges/{pid}")).json()["status"] == "SUCCESS"  # ...but done
