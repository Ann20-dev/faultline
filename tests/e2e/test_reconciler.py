"""The reconciler must say OK when things are fine, and catch each kind of break.

It runs with its own READ-ONLY database user, exactly as in production.
"""

import os

import asyncpg
import pytest
from harness import reversed_, settled

from faultline_common.db import create_pool
from reconciler import checks
from reconciler.checks import reconcile


@pytest.fixture
async def auditor(system):
    """Connections as the `reconciler` DB user, plus a one-call audit helper."""
    pay_db = await create_pool(os.environ["RECONCILER_PAYMENTS_DATABASE_URL"], max_size=2)
    led_db = await create_pool(os.environ["RECONCILER_LEDGER_DATABASE_URL"], max_size=2)

    async def audit(**kw):
        charges = (await system.provider_http.get("/settlements")).json()
        return await reconcile(pay_db, led_db, charges, **{"grace_s": 0, **kw})

    audit.payments_db = pay_db
    yield audit
    await pay_db.close()
    await led_db.close()


async def test_healthy_system_reports_ok(system, auditor):
    ok = await system.pay(300)
    assert await system.final(ok) == "SETTLED"
    await system.pump(lambda: settled(system))
    await system.configure_provider(decline_rate=1.0)
    declined = await system.pay(200)
    assert await system.final(declined) == "FAILED"
    poor = await system.pay(99_999)
    assert await system.final(poor) == "FAILED"
    await system.pump(lambda: _quiet(system))

    report = await auditor()

    assert report.ok, report.as_dict()
    assert report.payments_by_status == {"SETTLED": 1, "FAILED": 2}


async def test_catches_settled_payment_the_ledger_never_paid(system, auditor):
    """Simulates a bug: a payment marked SETTLED without telling the ledger."""
    pid = await system.pay(99_999)  # insufficient funds: nothing reserved, never charged
    assert await system.final(pid) == "FAILED"
    await system.payments_db.execute("UPDATE payments SET status = 'SETTLED' WHERE id = $1", pid)

    report = await auditor()

    assert not report.ok
    assert report.issues[checks.SETTLED_NOT_PAID_OUT] == 1
    assert report.issues[checks.SETTLED_UNKNOWN_TO_PROVIDER] == 1


async def test_catches_stuck_payment(system, auditor):
    await system.configure_provider(outage=True)
    pid = await system.pay(300)

    async def processing():
        return await system.status(pid) == "PROCESSING"

    await system.pump(processing)

    assert (await auditor(stuck_after_s=999)).ok  # young: fine, still in flight
    report = await auditor(stuck_after_s=0)  # pretend it's been in flight too long
    assert report.issues[checks.STUCK] == 1 and not report.ok


async def test_catches_provider_disagreement(system, auditor):
    """Provider's statement says it took the money; we refunded the customer."""
    await system.configure_provider(decline_rate=1.0)
    pid = await system.pay(300)
    assert await system.final(pid) == "FAILED"
    await system.pump(lambda: reversed_(system))
    system.provider_app.state.sim.charges[pid]["status"] = "SUCCESS"

    report = await auditor()

    assert report.issues[checks.PROVIDER_SUCCESS_WE_FAILED] == 1


async def test_reconciler_cannot_write(system, auditor):
    """Least privilege: an auditor that can change data could hide problems."""
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await auditor.payments_db.execute("UPDATE payments SET status = 'SETTLED'")


async def _quiet(system) -> bool:
    return await system.bal("system:suspense") == 0


async def test_payments_older_than_the_provider_statement_are_not_flagged(system, auditor):
    """Regression (Phase 4 rollback drill): provider-sim restarted, forgot its
    charges, and the reconciler flagged 25 healthy payments as
    settled_unknown_to_provider. A statement covers a period; judge only inside it."""
    pid = await system.pay(300)
    assert await system.final(pid) == "SETTLED"
    await system.pump(lambda: settled(system))
    await system.provider_http.post("/admin/reset")  # = provider restart

    report = await auditor()

    assert report.ok, report.as_dict()
    assert report.unverifiable_by_provider == 1
