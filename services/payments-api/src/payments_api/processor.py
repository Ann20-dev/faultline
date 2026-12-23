"""payments-processor process: reacts to the ledger, talks to the provider.

  payments.reserved  -> mark PROCESSING, ask the provider to charge
  payments.rejected  -> FAILED (insufficient funds)
  sweeper            -> PROCESSING for too long? Ask the provider directly.
                        This is what makes a LOST CALLBACK harmless.

Run it:  python -m payments_api.processor
"""

import asyncio
import json
import logging
import uuid

import asyncpg
import httpx
import nats

from faultline_common import telemetry
from faultline_common.consumer import durable_pull, run_consumer
from faultline_common.db import create_pool
from faultline_common.events import SUBJECT_REJECTED, SUBJECT_RESERVED, ensure_stream
from faultline_common.health import Health
from faultline_common.health import serve as serve_health
from payments_api.config import Settings
from payments_api.lifecycle import FINAL, PROVIDER_STATUS, finalize, mark_processing
from payments_api.provider import ProviderClient, ProviderError

log = logging.getLogger("payments-processor")

DURABLE = "payments-processor"
SUBJECTS = [SUBJECT_RESERVED, SUBJECT_REJECTED]


def make_handler(pool: asyncpg.Pool, provider: ProviderClient):
    async def handle(subject: str, event_id: uuid.UUID, event: dict) -> str:
        payment_id = uuid.UUID(event["payment_id"])
        if subject == SUBJECT_REJECTED:
            return await finalize(pool, payment_id, "FAILED", reason=event["reason"])

        # Mark first, then call. If we crash in between, redelivery calls again,
        # and the provider is idempotent on payment_id: still charged once.
        status = await mark_processing(pool, payment_id)
        if status in FINAL:
            return "ALREADY_FINAL"  # e.g. redelivered after the callback already came
        await provider.charge(payment_id, int(event["amount_minor"]), event["payer"])
        return "CHARGE_REQUESTED"  # raises ProviderError on outage => nak => retry

    return handle


async def sweep_once(pool: asyncpg.Pool, provider: ProviderClient, older_than_s: float) -> int:
    """Resolve payments stuck in PROCESSING. Returns how many were finalized."""
    stuck = await pool.fetch(
        "SELECT id, payer, amount_minor FROM payments WHERE status = 'PROCESSING'"
        " AND updated_at < now() - make_interval(secs => $1) ORDER BY updated_at LIMIT 50",
        older_than_s,
    )
    finalized = 0
    for p in stuck:
        try:
            charge = await provider.get_charge(p["id"])
            if charge is None:  # provider never got it (e.g. it was down): send again
                await provider.charge(p["id"], p["amount_minor"], p["payer"])
            elif charge["status"] in PROVIDER_STATUS:
                await finalize(
                    pool,
                    p["id"],
                    PROVIDER_STATUS[charge["status"]],
                    charge["provider_ref"],
                    charge.get("reason"),
                )
                finalized += 1
                log.info(json.dumps({"event": "sweeper.resolved", "payment_id": str(p["id"])}))
                continue
        except ProviderError as exc:
            log.warning(json.dumps({"event": "sweeper.provider_error", "error": str(exc)}))
        # Still pending: check again after another sweep_after_s, not every loop.
        await pool.execute(
            "UPDATE payments SET updated_at = now() WHERE id = $1 AND status = 'PROCESSING'",
            p["id"],
        )
    return finalized


async def run_sweeper(pool, provider, older_than_s: float, every_s: float = 5.0) -> None:
    while True:
        try:
            await sweep_once(pool, provider, older_than_s)
        except Exception as exc:
            log.warning(json.dumps({"event": "sweeper.error", "error": repr(exc)}))
        await asyncio.sleep(every_s)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    telemetry.setup("payments-processor")
    settings = Settings()
    pool = await create_pool(settings.database_url)
    health = Health()
    await serve_health(health)  # probes answer even before NATS is reachable
    nc = await nats.connect(settings.nats_url, max_reconnect_attempts=-1)
    health.add_check("nats_connected", lambda: nc.is_connected)
    js = nc.jetstream()
    await ensure_stream(js)
    sub = await durable_pull(js, DURABLE, SUBJECTS)
    async with httpx.AsyncClient(base_url=settings.provider_url, timeout=5) as http:
        provider = ProviderClient(http, settings.callback_url)
        log.info(json.dumps({"event": "processor.started"}))
        async with asyncio.TaskGroup() as tg:  # if either loop dies, both stop: no zombie half
            tg.create_task(run_consumer(sub, make_handler(pool, provider), log, health))
            tg.create_task(run_sweeper(pool, provider, settings.sweep_after_s))


if __name__ == "__main__":
    asyncio.run(main())
