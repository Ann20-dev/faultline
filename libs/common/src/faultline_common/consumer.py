"""JetStream durable pull consumer, shared by every service that consumes events.

The one rule: the handler commits its work FIRST, we ack SECOND.
  * Crash after commit, before ack -> redelivered -> handler sees a duplicate -> ack. Safe.
  * Ack first, crash before commit -> the event is gone and the work never happened. LOST.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable

import nats.errors
from nats.js import JetStreamContext
from nats.js.api import AckPolicy, ConsumerConfig

from faultline_common import telemetry
from faultline_common.events import STREAM
from faultline_common.health import Health
from faultline_common.metrics import EVENT_ERRORS, EVENT_SECONDS, EVENTS_HANDLED

# handler(subject, event_id, event) -> outcome (a short string, for logs/metrics).
# It must be idempotent, and raise if the work could not be done (=> retried).
Handler = Callable[[str, uuid.UUID, dict], Awaitable[str]]

MAX_RETRY_DELAY_S = 30


async def durable_pull(js: JetStreamContext, durable: str, subjects: list[str]):
    """Create (or update) a durable consumer and bind to it.

    Durable: NATS remembers how far this consumer got, across restarts.
    Pull: we ask for batches when ready, so a slow worker is never flooded.
    """
    await js.add_consumer(
        STREAM,
        ConsumerConfig(
            durable_name=durable,
            filter_subjects=subjects,
            ack_policy=AckPolicy.EXPLICIT,  # we decide when a message is done
            ack_wait=30,  # no ack within 30 s -> NATS redelivers
            max_deliver=-1,  # keep retrying; a provider outage can last minutes
        ),
    )
    return await js.pull_subscribe_bind(durable=durable, stream=STREAM)


async def process_batch(
    sub, handler: Handler, log: logging.Logger, batch: int = 50, wait_s: float = 1.0
) -> int:
    """Fetch and handle up to `batch` messages. Returns how many were acked."""
    try:
        msgs = await sub.fetch(batch, timeout=wait_s)
    except nats.errors.TimeoutError:
        return 0  # nothing to do
    acked = 0
    for msg in msgs:
        event_id = uuid.UUID(msg.headers["Nats-Msg-Id"])
        try:
            with (
                telemetry.consumer_span(msg.subject, msg.headers),
                EVENT_SECONDS.labels(msg.subject).time(),
            ):
                outcome = await handler(msg.subject, event_id, json.loads(msg.data))
        except Exception as exc:
            EVENT_ERRORS.labels(msg.subject).inc()
            # Don't ack. Ask for redelivery later, backing off: 1, 2, 4 ... 30 s.
            attempt = msg.metadata.num_delivered
            delay = min(2 ** (attempt - 1), MAX_RETRY_DELAY_S)
            log.warning(
                json.dumps(
                    {
                        "event": "consume.error",
                        "subject": msg.subject,
                        "attempt": attempt,
                        "retry_in_s": delay,
                        "error": repr(exc),
                    }
                )
            )
            await msg.nak(delay=delay)
            continue
        await msg.ack()
        EVENTS_HANDLED.labels(msg.subject, str(outcome)).inc()
        acked += 1
        log.info(
            json.dumps(
                {
                    "event": "consume.handled",
                    "subject": msg.subject,
                    "event_id": str(event_id),
                    "outcome": str(outcome),
                }
            )
        )
    return acked


async def run_consumer(
    sub, handler: Handler, log: logging.Logger, health: Health | None = None
) -> None:
    while True:
        if health:
            health.beat()
        try:
            await process_batch(sub, handler, log)
            if health:
                health.success()  # fetched (or timed out cleanly): we're talking to NATS
        except Exception as exc:  # NATS reconnecting etc.: keep going
            log.warning(json.dumps({"event": "consume.loop_error", "error": repr(exc)}))
            await asyncio.sleep(1)
