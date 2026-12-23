"""make demo: real payments through the running stack, with the provider misbehaving.

Funds three wallets, turns on provider chaos, sends payments (each one retried
1-3 times at once, like a flaky phone), waits for them to finish, then asks the
reconciler for its verdict. Every number printed is measured, not assumed.
"""

import asyncio
import os
import random
import sys
import time
import uuid

import httpx

from faultline_common.db import create_pool
from ledger_worker.ledger import fund_wallet

# Compose defaults (8001-8003); the kind cluster maps the same services to 8081-8083.
API = os.environ.get("DEMO_API", "http://127.0.0.1:8001")
PROVIDER = os.environ.get("DEMO_PROVIDER", "http://127.0.0.1:8002")
RECONCILER = os.environ.get("DEMO_RECONCILER", "http://127.0.0.1:8003")
WALLETS = ["wallet:alice", "wallet:bob", "wallet:carol"]
MERCHANTS = ["merchant:duka", "merchant:mama-mboga"]
CHAOS = {
    "min_delay_ms": 100,
    "max_delay_ms": 800,
    "decline_rate": 0.1,
    "error_rate": 0.1,
    "duplicate_callback_rate": 0.3,
    "lost_callback_rate": 0.1,
}
N = int(os.environ.get("DEMO_PAYMENTS", "30"))


async def wait_healthy(http: httpx.AsyncClient) -> None:
    for url in (API, PROVIDER, RECONCILER):
        for _ in range(60):
            try:
                if (await http.get(f"{url}/healthz")).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
        else:
            sys.exit(f"{url} is not healthy. Is the stack up? (make up)")


async def pay(http: httpx.AsyncClient, rng: random.Random) -> str:
    body = {
        "payer": rng.choice(WALLETS),
        "payee": rng.choice(MERCHANTS),
        "amount_minor": rng.randint(50, 2_000) * 100,  # 50 - 2,000 KES
    }
    key = f"demo-{uuid.uuid4()}"
    tries = rng.randint(1, 3)  # the phone retries, all at once
    responses = await asyncio.gather(
        *[
            http.post(f"{API}/payments", json=body, headers={"Idempotency-Key": key})
            for _ in range(tries)
        ]
    )
    ids = {r.json()["payment_id"] for r in responses}
    assert len(ids) == 1, f"retries created different payments: {ids}"
    return ids.pop()


async def main() -> None:
    rng = random.Random(os.environ.get("DEMO_SEED"))  # noqa: S311
    ledger = await create_pool(os.environ["LEDGER_DATABASE_URL"], max_size=2)
    async with httpx.AsyncClient(timeout=10) as http:
        await wait_healthy(http)
        await http.post(f"{PROVIDER}/admin/reset")
        await http.put(f"{PROVIDER}/admin/config", json=CHAOS)
        for w in WALLETS:
            await fund_wallet(ledger, w, 20_000_00)  # 20,000 KES each
        print(f"Provider chaos: {CHAOS}")
        print(f"Sending {N} payments (each retried 1-3x concurrently)...")

        t0 = time.monotonic()
        ids = [await pay(http, rng) for _ in range(N)]

        pending = set(ids)
        while pending and time.monotonic() - t0 < 120:
            for pid in list(pending):
                if (await http.get(f"{API}/payments/{pid}")).json()["status"] in (
                    "SETTLED",
                    "FAILED",
                ):
                    pending.discard(pid)
            await asyncio.sleep(1)
        elapsed = time.monotonic() - t0

        statuses = [(await http.get(f"{API}/payments/{pid}")).json() for pid in ids]
        stats = (await http.get(f"{PROVIDER}/admin/stats")).json()

        print(
            f"\nAll {N} payments final after {elapsed:.1f}s"
            if not pending
            else f"\n{len(pending)} NOT final!"
        )
        for s in ("SETTLED", "FAILED"):
            print(f"  {s:8} {sum(p['status'] == s for p in statuses)}")
        print(
            f"Provider misbehaved: {stats['duplicates_sent']} duplicate callbacks, "
            f"{stats['callbacks_lost']} lost callbacks"
        )

        print("\nWaiting for the reconciler (grace period)...")
        report = None
        for _ in range(40):
            report = (await http.get(f"{RECONCILER}/report")).json()
            if report.get("ok") and report.get("suspense_minor") == 0:
                break
            await asyncio.sleep(2)
    await ledger.close()

    print(f"  ledger total      {report['ledger_total_minor']} (must be 0)")
    print(f"  money in flight   {report['suspense_minor']}")
    print(f"  issues            {sum(report['issues'].values())}")
    print(f"\nCORE PROMISE: {'HELD ✅' if report['ok'] else 'BROKEN ❌'}")
    if not report["ok"]:
        print(report)
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
