"""Outbox relay: moves committed events from the outbox table to NATS JetStream.

Delivery guarantee: AT-LEAST-ONCE.
  * An event is marked published only after JetStream acknowledged it.
  * If we crash between the ack and our COMMIT, the event is sent again on
    restart. JetStream drops the repeat because it has the same Nats-Msg-Id
    (within the stream's duplicate window). Consumers ALSO dedupe, because
    "the broker usually dedupes" is not a guarantee we bet money on.

Run it:  python -m payments_api.relay
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

import asyncpg
import nats
from nats.js import JetStreamContext
from nats.js.api import StorageType, StreamConfig
from nats.js.errors import BadRequestError

from payments_api.config import Settings
from payments_api.db import create_pool

log = logging.getLogger("relay")

STREAM = "PAYMENTS"
DUPLICATE_WINDOW_S = 600  # 10 min: longer than any realistic relay restart

# publish(subject, payload, msg_id) -> None; raises if the broker did not ack.
Publish = Callable[[str, bytes, str], Awaitable[None]]


async def ensure_stream(js: JetStreamContext) -> None:
    """Create the stream, or bring an existing one up to date. Safe to call often."""
    config = StreamConfig(
        name=STREAM,
        subjects=["payments.>"],
        storage=StorageType.FILE,  # survives a NATS restart
        duplicate_window=DUPLICATE_WINDOW_S,
    )
    try:
        await js.add_stream(config)
    except BadRequestError:
        await js.update_stream(config)


def jetstream_publisher(js: JetStreamContext) -> Publish:
    async def publish(subject: str, payload: bytes, msg_id: str) -> None:
        await js.publish(subject, payload, timeout=5, headers={"Nats-Msg-Id": msg_id})

    return publish


async def relay_once(pool: asyncpg.Pool, publish: Publish, batch_size: int = 100) -> int:
    """Publish one batch of unpublished events. Returns how many were published.

    If publish raises, the transaction rolls back and every row in the batch
    stays unpublished, to be retried. Nothing is lost; at worst re-sent.
    """
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """
            SELECT id, subject, payload::text AS payload
            FROM outbox
            WHERE published_at IS NULL
            ORDER BY created_at
            LIMIT $1
            FOR UPDATE SKIP LOCKED
            """,
            batch_size,
        )
        for row in rows:
            await publish(row["subject"], row["payload"].encode(), str(row["id"]))
        if rows:
            await conn.execute(
                "UPDATE outbox SET published_at = now() WHERE id = ANY($1::uuid[])",
                [r["id"] for r in rows],
            )
        return len(rows)


async def run_forever(pool: asyncpg.Pool, publish: Publish, idle_sleep: float = 0.5) -> None:
    backoff = idle_sleep
    while True:
        try:
            published = await relay_once(pool, publish)
            backoff = idle_sleep
            if published:
                log.info(json.dumps({"event": "relay.published", "count": published}))
                continue  # there may be more: go again without sleeping
        except Exception as exc:  # broker or DB down: keep the process alive and retry
            log.warning(json.dumps({"event": "relay.error", "error": repr(exc)}))
            backoff = min(backoff * 2, 10)  # exponential backoff, capped
        await asyncio.sleep(backoff)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings()
    pool = await create_pool(settings.database_url)
    nc = await nats.connect(settings.nats_url, max_reconnect_attempts=-1)
    js = nc.jetstream()
    await ensure_stream(js)
    log.info(json.dumps({"event": "relay.started"}))
    await run_forever(pool, jetstream_publisher(js))


if __name__ == "__main__":
    asyncio.run(main())
