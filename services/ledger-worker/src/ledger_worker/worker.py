"""ledger-worker process: consume payment events and post them to the ledger.

Run it:  python -m ledger_worker.worker
"""

import asyncio
import json
import logging
import uuid

import asyncpg
import nats

from faultline_common import telemetry
from faultline_common.consumer import durable_pull, run_consumer
from faultline_common.db import create_pool, migrate
from faultline_common.events import (
    SUBJECT_ACCEPTED,
    SUBJECT_FAILED,
    SUBJECT_SETTLED,
    ensure_stream,
)
from faultline_common.health import Health
from faultline_common.health import serve as serve_health
from ledger_worker.config import Settings
from ledger_worker.ledger import (
    handle_payment_accepted,
    handle_payment_failed,
    handle_payment_settled,
)

log = logging.getLogger("ledger-worker")

DURABLE = "ledger-worker"
SUBJECTS = [SUBJECT_ACCEPTED, SUBJECT_SETTLED, SUBJECT_FAILED]

HANDLERS = {
    SUBJECT_ACCEPTED: handle_payment_accepted,
    SUBJECT_SETTLED: handle_payment_settled,
    SUBJECT_FAILED: handle_payment_failed,
}


def make_handler(pool: asyncpg.Pool):
    async def handle(subject: str, event_id: uuid.UUID, event: dict) -> str:
        return await HANDLERS[subject](pool, event_id, event)

    return handle


async def subscribe(js):
    return await durable_pull(js, DURABLE, SUBJECTS)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    telemetry.setup("ledger-worker")
    settings = Settings()
    pool = await create_pool(settings.database_url)
    await migrate(pool, "ledger_worker.migrations")
    health = Health()
    await serve_health(health)  # probes answer even before NATS is reachable
    nc = await nats.connect(settings.nats_url, max_reconnect_attempts=-1)
    health.add_check("nats_connected", lambda: nc.is_connected)
    js = nc.jetstream()
    await ensure_stream(js)
    sub = await subscribe(js)
    log.info(json.dumps({"event": "ledger.started"}))
    await run_consumer(sub, make_handler(pool), log, health)


if __name__ == "__main__":
    asyncio.run(main())
