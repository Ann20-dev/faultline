"""Steady payment traffic for canary drills (make bad-deploy) — measured, not assumed.

Funds a few wallets, turns provider chaos OFF (so any errors come from the code
under test), then POSTs payments at LOAD_RPS until stopped (SIGTERM/SIGINT) or
LOAD_SECONDS pass. On exit it writes a JSON summary: status codes, latency
percentiles, and when the first and last 5xx were seen.
"""

import asyncio
import json
import os
import random
import signal
import time
import uuid

import httpx

from faultline_common.db import create_pool
from ledger_worker.ledger import fund_wallet

API = os.environ.get("DEMO_API", "http://127.0.0.1:8081")
PROVIDER = os.environ.get("DEMO_PROVIDER", "http://127.0.0.1:8082")
RPS = float(os.environ.get("LOAD_RPS", "5"))
SECONDS = float(os.environ.get("LOAD_SECONDS", "900"))
OUT = os.environ.get("LOAD_OUT", "load-summary.json")
WALLETS = [f"wallet:load-{i}" for i in range(4)]


async def main() -> dict:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    ledger = await create_pool(os.environ["LEDGER_DATABASE_URL"], max_size=2)
    for w in WALLETS:
        await fund_wallet(ledger, w, 1_000_000_00)  # plenty: amounts below are tiny
    await ledger.close()

    codes: dict[str, int] = {}
    latencies: list[float] = []
    first_5xx = last_5xx = last_5xx_epoch = None
    rng = random.Random()  # noqa: S311 (traffic shape, not crypto)
    start = time.time()

    # No keep-alive: like thousands of phones, each request is its own connection.
    # (Kubernetes Services balance CONNECTIONS; one pooled connection would pin
    # all traffic to one pod and a replica-ratio canary would see none of it.)
    limits = httpx.Limits(max_keepalive_connections=0)
    async with httpx.AsyncClient(timeout=10, limits=limits) as http:
        await http.put(f"{PROVIDER}/admin/config", json={})  # defaults = no chaos

        async def one() -> None:
            nonlocal first_5xx, last_5xx, last_5xx_epoch
            body = {
                "payer": rng.choice(WALLETS),
                "payee": "merchant:duka",
                "amount_minor": rng.randint(1, 20) * 100,
            }
            t0 = time.perf_counter()
            try:
                key = {"Idempotency-Key": f"load-{uuid.uuid4()}"}
                r = await http.post(f"{API}/payments", json=body, headers=key)
                code = str(r.status_code)
            except httpx.HTTPError as exc:
                code = type(exc).__name__
            latencies.append(time.perf_counter() - t0)
            codes[code] = codes.get(code, 0) + 1
            if code.startswith("5") or not code.isdigit():
                now = time.time() - start
                first_5xx = first_5xx if first_5xx is not None else now
                last_5xx = now
                last_5xx_epoch = time.time()

        tasks: set[asyncio.Task] = set()
        while not stop.is_set() and time.time() - start < SECONDS:
            t = asyncio.create_task(one())
            tasks.add(t)
            t.add_done_callback(tasks.discard)
            try:
                await asyncio.wait_for(stop.wait(), timeout=1 / RPS)
            except TimeoutError:
                pass
        await asyncio.gather(*tasks)

    latencies.sort()

    def pct(p: float) -> float | None:
        return round(latencies[int(p * (len(latencies) - 1))], 3) if latencies else None

    summary = {
        "duration_s": round(time.time() - start, 1),
        "requests": len(latencies),
        "status_codes": codes,
        "p50_s": pct(0.5),
        "p99_s": pct(0.99),
        "first_5xx_at_s": None if first_5xx is None else round(first_5xx, 1),
        "last_5xx_at_s": None if last_5xx is None else round(last_5xx, 1),
        "last_5xx_epoch": last_5xx_epoch,
    }
    return summary


if __name__ == "__main__":
    result = asyncio.run(main())
    with open(OUT, "w") as f:  # after the loop: no blocking I/O inside async code
        json.dump(result, f, indent=2)
    print(json.dumps(result))
