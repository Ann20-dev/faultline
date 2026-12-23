"""Transactional outbox + relay, shared by every service that publishes events.

Delivery guarantee: AT-LEAST-ONCE.
  * An event is marked published only after JetStream acknowledged it.
  * If we crash between the ack and our COMMIT, the event is sent again on
    restart. JetStream drops the repeat because it has the same Nats-Msg-Id
    (within the stream's duplicate window). Consumers ALSO dedupe, because
    "the broker usually dedupes" is not a guarantee we bet money on.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable

import asyncpg
from nats.js import JetStreamContext

from faultline_common import telemetry
from faultline_common.health import Health
from faultline_common.metrics import (
    OUTBOX_OLDEST_AGE,
    OUTBOX_PENDING,
    OUTBOX_PUBLISHED,
    RELAY_ERRORS,
)

# publish(subject, payload, msg_id, headers) -> None; raises if the broker did not ack.
Publish = Callable[[str, bytes, str, dict[str, str]], Awaitable[None]]


async def add_event(conn: asyncpg.Connection, aggregate_id: uuid.UUID, subject: str, payload: dict):
    """Write an event to the outbox. Call it INSIDE the transaction that made the change."""
    await conn.execute(
        "INSERT INTO outbox (id, aggregate_id, subject, payload, trace_context)"
        " VALUES ($1, $2, $3, $4::jsonb, $5::jsonb)",
        uuid.uuid4(),
        aggregate_id,
        subject,
        json.dumps(payload),
        json.dumps(telemetry.inject()),  # so the consumer's span joins this trace
    )


def jetstream_publisher(js: JetStreamContext) -> Publish:
    async def publish(subject: str, payload: bytes, msg_id: str, headers: dict[str, str]) -> None:
        await js.publish(subject, payload, timeout=5, headers={**headers, "Nats-Msg-Id": msg_id})

    return publish


async def relay_once(pool: asyncpg.Pool, publish: Publish, batch_size: int = 100) -> int:
    """Publish one batch of unpublished events. Returns how many were published.

    If publish raises, the transaction rolls back and every row in the batch
    stays unpublished, to be retried. Nothing is lost; at worst re-sent.
    FOR UPDATE SKIP LOCKED lets several relays run without sending a row twice
    at the same time or blocking each other.
    """
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """
            SELECT id, subject, payload::text AS payload, trace_context::text AS trace
            FROM outbox
            WHERE published_at IS NULL
            ORDER BY created_at
            LIMIT $1
            FOR UPDATE SKIP LOCKED
            """,
            batch_size,
        )
        for row in rows:
            headers = json.loads(row["trace"]) if row["trace"] else {}
            with telemetry.publish_span(row["subject"], headers):
                headers = telemetry.inject() or headers  # now parented on the publish span
                await publish(row["subject"], row["payload"].encode(), str(row["id"]), headers)
        if rows:
            await conn.execute(
                "UPDATE outbox SET published_at = now() WHERE id = ANY($1::uuid[])",
                [r["id"] for r in rows],
            )
        return len(rows)


async def outbox_backlog(pool: asyncpg.Pool) -> tuple[int, float]:
    """(pending events, age of the oldest in seconds). Uses the partial index."""
    row = await pool.fetchrow(
        "SELECT count(*) AS n, COALESCE(EXTRACT(EPOCH FROM now() - min(created_at)), 0) AS age"
        " FROM outbox WHERE published_at IS NULL"
    )
    return row["n"], float(row["age"])


async def run_relay(
    pool: asyncpg.Pool, publish: Publish, log: logging.Logger, health: Health | None = None
) -> None:
    idle_sleep = 0.5
    backoff = idle_sleep
    while True:
        if health:
            health.beat()
        try:
            published = await relay_once(pool, publish)
            OUTBOX_PUBLISHED.inc(published)
            pending, age = await outbox_backlog(pool)
            OUTBOX_PENDING.set(pending)
            OUTBOX_OLDEST_AGE.set(age)
            if health:
                health.success()
            backoff = idle_sleep
            if published:
                log.info(json.dumps({"event": "relay.published", "count": published}))
                continue  # there may be more: go again without sleeping
        except Exception as exc:  # broker or DB down: keep the process alive and retry
            RELAY_ERRORS.inc()
            log.warning(json.dumps({"event": "relay.error", "error": repr(exc)}))
            backoff = min(backoff * 2, 10)  # exponential backoff, capped
        await asyncio.sleep(backoff)
