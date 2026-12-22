"""NATS plumbing: pull events from JetStream, apply them, then ack.

Order matters: COMMIT to the database first, ack to NATS second.
  * Crash after commit, before ack -> NATS redelivers -> inbox says DUPLICATE -> ack. Safe.
  * Ack first, crash before commit -> event gone, payment never reserved. LOST.
So we ack only after the work is durable.

Run it:  python -m ledger_worker.worker
"""

import asyncio
import json
import logging
import uuid

import nats
import nats.errors
from nats.js import JetStreamContext
from nats.js.api import AckPolicy, ConsumerConfig
from pydantic_settings import BaseSettings, SettingsConfigDict

from faultline_common.db import create_pool, migrate
from faultline_common.events import STREAM, SUBJECT_ACCEPTED, ensure_stream
from ledger_worker.ledger import handle_payment_accepted

log = logging.getLogger("ledger-worker")

DURABLE = "ledger-worker"  # durable = NATS remembers our position across restarts
MAX_DELIVER = 10  # after 10 failed attempts, stop retrying (a "poison" message)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LEDGER_")
    database_url: str
    nats_url: str = "nats://127.0.0.1:54222"


async def subscribe(js: JetStreamContext):
    return await js.pull_subscribe(
        SUBJECT_ACCEPTED,
        durable=DURABLE,
        stream=STREAM,
        config=ConsumerConfig(
            ack_policy=AckPolicy.EXPLICIT,  # we decide when a message is done
            ack_wait=30,  # no ack within 30 s -> NATS redelivers
            max_deliver=MAX_DELIVER,
        ),
    )


async def process_batch(sub, pool, batch: int = 50, wait_s: float = 1.0) -> int:
    """Fetch and handle up to `batch` messages. Returns how many were acked."""
    try:
        msgs = await sub.fetch(batch, timeout=wait_s)
    except nats.errors.TimeoutError:
        return 0  # nothing to do
    acked = 0
    for msg in msgs:
        try:
            event_id = uuid.UUID(msg.headers["Nats-Msg-Id"])
            outcome = await handle_payment_accepted(pool, event_id, json.loads(msg.data))
        except Exception as exc:
            # Don't ack: NATS will redeliver after ack_wait. nak() asks for it sooner.
            log.warning(json.dumps({"event": "ledger.error", "error": repr(exc)}))
            await msg.nak(delay=1)
            continue
        await msg.ack()
        acked += 1
        log.info(
            json.dumps({"event": "ledger.handled", "event_id": str(event_id), "outcome": outcome})
        )
    return acked


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings()
    pool = await create_pool(settings.database_url)
    await migrate(pool, "ledger_worker.migrations")
    nc = await nats.connect(settings.nats_url, max_reconnect_attempts=-1)
    js = nc.jetstream()
    await ensure_stream(js)
    sub = await subscribe(js)
    log.info(json.dumps({"event": "ledger.started"}))
    while True:
        try:
            await process_batch(sub, pool)
        except Exception as exc:  # NATS reconnecting etc.: keep going
            log.warning(json.dumps({"event": "ledger.loop_error", "error": repr(exc)}))
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
