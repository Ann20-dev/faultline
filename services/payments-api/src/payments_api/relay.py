"""payments-api outbox relay. Run it:  python -m payments_api.relay

The relay logic lives in faultline_common.outbox (shared with the ledger).
"""

import asyncio
import json
import logging

import nats

from faultline_common import telemetry
from faultline_common.db import create_pool, migrate
from faultline_common.events import ensure_stream
from faultline_common.health import Health
from faultline_common.health import serve as serve_health
from faultline_common.outbox import jetstream_publisher, relay_once, run_relay
from payments_api.config import Settings

__all__ = ["jetstream_publisher", "relay_once"]

log = logging.getLogger("payments-relay")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    telemetry.setup("payments-relay")
    settings = Settings()
    pool = await create_pool(settings.database_url, max_size=2)
    await migrate(pool, "payments_api.migrations")
    health = Health()
    await serve_health(health)  # probes answer even before NATS is reachable
    nc = await nats.connect(settings.nats_url, max_reconnect_attempts=-1)
    health.add_check("nats_connected", lambda: nc.is_connected)
    js = nc.jetstream()
    await ensure_stream(js)
    log.info(json.dumps({"event": "relay.started"}))
    await run_relay(pool, jetstream_publisher(js), log, health)


if __name__ == "__main__":
    asyncio.run(main())
