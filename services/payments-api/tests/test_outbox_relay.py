"""The relay must never lose an event, and its re-sends must be harmless."""

import json
import os
import uuid

import nats
import pytest

from faultline_common.events import STREAM, ensure_stream
from payments_api.relay import jetstream_publisher, relay_once

BODY = {"payer": "wallet:alice", "payee": "wallet:duka", "amount_minor": 50_000}


@pytest.fixture
async def js():
    nc = await nats.connect(os.environ.get("PAYMENTS_NATS_URL", "nats://127.0.0.1:54222"))
    js = nc.jetstream()
    await ensure_stream(js)
    await js.purge_stream(STREAM)
    yield js
    await nc.close()


async def accept(client, n: int = 1) -> list[str]:
    ids = []
    for _ in range(n):
        r = await client.post(
            "/payments", json=BODY, headers={"Idempotency-Key": f"t-{uuid.uuid4()}"}
        )
        ids.append(r.json()["payment_id"])
    return ids


async def stream_count(js) -> int:
    return (await js.stream_info(STREAM)).state.messages


async def unpublished(db) -> int:
    return await db.fetchval("SELECT count(*) FROM outbox WHERE published_at IS NULL")


async def test_relay_publishes_event_and_marks_it(client, db, js):
    [payment_id] = await accept(client)

    assert await relay_once(db, jetstream_publisher(js)) == 1

    assert await unpublished(db) == 0
    assert await stream_count(js) == 1
    msg = await js.get_last_msg(STREAM, "payments.accepted")
    assert json.loads(msg.data)["payment_id"] == payment_id


async def test_nothing_to_do_is_a_noop(client, db, js):
    assert await relay_once(db, jetstream_publisher(js)) == 0


async def test_broker_down_keeps_events_for_retry(client, db, js):
    """NATS is unreachable: the batch rolls back; nothing is lost."""
    await accept(client, n=3)

    async def broken_publish(subject, payload, msg_id, headers):
        raise ConnectionError("NATS is down")

    with pytest.raises(ConnectionError):
        await relay_once(db, broken_publish)
    assert await unpublished(db) == 3  # still waiting, safe

    # NATS is back: everything goes out.
    assert await relay_once(db, jetstream_publisher(js)) == 3
    assert await stream_count(js) == 3


async def test_crash_after_ack_resend_is_deduplicated(client, db, js):
    """Simulates: broker acked, relay crashed before COMMIT, relay restarts."""
    await accept(client, n=2)
    await relay_once(db, jetstream_publisher(js))
    await db.execute("UPDATE outbox SET published_at = NULL")  # "the commit never happened"

    assert await relay_once(db, jetstream_publisher(js)) == 2  # relay re-sends both...
    assert await stream_count(js) == 2  # ...JetStream keeps only one copy of each
