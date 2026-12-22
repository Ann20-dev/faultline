"""Callbacks, processor and sweeper: provider chaos must not break the promise."""

import json
import os
import uuid

from faultline_common.signing import HEADER, sign
from payments_api.processor import make_handler, sweep_once
from payments_api.provider import ProviderError

BODY = {"payer": "wallet:alice", "payee": "wallet:duka", "amount_minor": 50_000}


async def new_payment(client) -> str:
    r = await client.post("/payments", json=BODY, headers={"Idempotency-Key": f"t-{uuid.uuid4()}"})
    return r.json()["payment_id"]


async def callback(client, payment_id, status="SUCCESS", secret=None):
    body = json.dumps(
        {"payment_id": payment_id, "provider_ref": "MPX1", "status": status, "reason": None}
    ).encode()
    sig = sign(secret or os.environ["PAYMENTS_PROVIDER_SECRET"], body)
    return await client.post("/callbacks/provider", content=body, headers={HEADER: sig})


async def status_of(client, payment_id) -> str:
    return (await client.get(f"/payments/{payment_id}")).json()["status"]


async def events(db, subject) -> int:
    return await db.fetchval("SELECT count(*) FROM outbox WHERE subject = $1", subject)


class FakeProvider:
    def __init__(self, charges=None, down=False):
        self.charges = charges or {}
        self.down = down
        self.charge_calls = 0

    async def charge(self, payment_id, amount_minor, payer):
        self.charge_calls += 1
        if self.down:
            raise ProviderError("down")
        return {"status": "PENDING"}

    async def get_charge(self, payment_id):
        if self.down:
            raise ProviderError("down")
        return self.charges.get(str(payment_id))


async def test_success_callback_settles_and_tells_ledger(client, db):
    pid = await new_payment(client)
    r = await callback(client, pid, "SUCCESS")

    assert r.json() == {"result": "APPLIED"}
    assert await status_of(client, pid) == "SETTLED"
    assert await events(db, "payments.settled") == 1


async def test_duplicate_callback_changes_nothing(client, db):
    pid = await new_payment(client)
    await callback(client, pid, "SUCCESS")
    r = await callback(client, pid, "SUCCESS")

    assert r.status_code == 200 and r.json() == {"result": "DUPLICATE"}
    assert await events(db, "payments.settled") == 1  # ledger is told once


async def test_contradicting_callback_is_flagged_not_applied(client, db):
    pid = await new_payment(client)
    await callback(client, pid, "SUCCESS")
    r = await callback(client, pid, "FAILED")

    assert r.json() == {"result": "CONFLICT"}
    assert await status_of(client, pid) == "SETTLED"


async def test_forged_callback_is_rejected(client, db):
    pid = await new_payment(client)
    r = await callback(client, pid, "SUCCESS", secret="attacker-guess")

    assert r.status_code == 401
    assert await status_of(client, pid) == "ACCEPTED"


async def test_callback_for_unknown_payment_is_404(client, db):
    assert (await callback(client, str(uuid.uuid4()))).status_code == 404


async def test_reserved_event_marks_processing_and_charges(client, db):
    pid = await new_payment(client)
    provider = FakeProvider()
    handle = make_handler(db, provider)

    out = await handle("payments.reserved", uuid.uuid4(), {**BODY, "payment_id": pid})

    assert out == "CHARGE_REQUESTED" and provider.charge_calls == 1
    assert await status_of(client, pid) == "PROCESSING"


async def test_provider_down_raises_so_event_is_retried(client, db):
    pid = await new_payment(client)
    handle = make_handler(db, FakeProvider(down=True))
    try:
        await handle("payments.reserved", uuid.uuid4(), {**BODY, "payment_id": pid})
        raise AssertionError("expected ProviderError")
    except ProviderError:
        pass  # => the consumer naks => NATS redelivers later
    assert await status_of(client, pid) == "PROCESSING"


async def test_rejected_event_fails_payment(client, db):
    pid = await new_payment(client)
    handle = make_handler(db, FakeProvider())
    await handle("payments.rejected", uuid.uuid4(), {"payment_id": pid, "reason": "NO_MONEY"})

    assert await status_of(client, pid) == "FAILED"
    assert await events(db, "payments.failed") == 1  # ledger checks: nothing to reverse


async def test_sweeper_recovers_lost_callback(client, db):
    pid = await new_payment(client)
    await make_handler(db, FakeProvider())(
        "payments.reserved", uuid.uuid4(), {**BODY, "payment_id": pid}
    )
    provider = FakeProvider(charges={pid: {"status": "SUCCESS", "provider_ref": "MPX9"}})

    assert await sweep_once(db, provider, older_than_s=0) == 1
    assert await status_of(client, pid) == "SETTLED"


async def test_sweeper_resends_charge_provider_never_got(client, db):
    pid = await new_payment(client)
    await make_handler(db, FakeProvider())(
        "payments.reserved", uuid.uuid4(), {**BODY, "payment_id": pid}
    )
    provider = FakeProvider(charges={})  # provider has no record of it

    assert await sweep_once(db, provider, older_than_s=0) == 0
    assert provider.charge_calls == 1
    assert await status_of(client, pid) == "PROCESSING"
