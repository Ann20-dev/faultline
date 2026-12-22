"""Ledger outbox relay. Run it:  python -m ledger_worker.relay"""

import asyncio
import json
import logging

import nats

from faultline_common.db import create_pool, migrate
from faultline_common.events import ensure_stream
from faultline_common.outbox import jetstream_publisher, run_relay
from ledger_worker.config import Settings

log = logging.getLogger("ledger-relay")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings()
    pool = await create_pool(settings.database_url, max_size=2)
    await migrate(pool, "ledger_worker.migrations")
    nc = await nats.connect(settings.nats_url, max_reconnect_attempts=-1)
    js = nc.jetstream()
    await ensure_stream(js)
    log.info(json.dumps({"event": "relay.started"}))
    await run_relay(pool, jetstream_publisher(js), log)


if __name__ == "__main__":
    asyncio.run(main())
