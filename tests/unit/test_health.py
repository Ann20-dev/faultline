"""Worker probes. Regression test for the Phase 1 incident (relay pointed at the
wrong NATS port, container showed 'Up', nothing was published)."""

import asyncio

import httpx

from faultline_common.health import Health, serve


async def get(port: int, path: str) -> httpx.Response:
    async with httpx.AsyncClient() as c:
        return await c.get(f"http://127.0.0.1:{port}{path}")


async def start(health: Health) -> tuple[asyncio.Server, int]:
    server = await serve(health, port=0)  # port 0: pick any free port
    return server, server.sockets[0].getsockname()[1]


async def test_wrong_nats_port_makes_worker_not_ready_but_alive():
    health = Health()
    health.add_check("nats_connected", lambda: False)  # can't reach NATS
    health.beat()  # but the loop is still turning
    server, port = await start(health)
    try:
        ready = await get(port, "/readyz")
        assert ready.status_code == 503  # => pod shows 0/1 READY, alert can fire
        assert ready.json() == {"nats_connected": False, "recent_progress": False}
        assert (await get(port, "/healthz")).status_code == 200  # => NOT restarted
    finally:
        server.close()


async def test_healthy_worker_is_ready():
    health = Health()
    health.add_check("nats_connected", lambda: True)
    health.success()
    server, port = await start(health)
    try:
        assert (await get(port, "/readyz")).status_code == 200
        assert b"faultline_" in (await get(port, "/metrics")).content
    finally:
        server.close()


async def test_stalled_loop_fails_liveness():
    health = Health(stall_after_s=0.01)
    await asyncio.sleep(0.05)  # loop hasn't beaten: it's hung
    server, port = await start(health)
    try:
        assert (await get(port, "/healthz")).status_code == 503  # => restart the pod
    finally:
        server.close()


def test_trace_id_is_added_to_json_logs():
    import json
    import logging

    from opentelemetry.sdk.trace import TracerProvider

    from faultline_common.telemetry import TraceIdFilter

    tracer = TracerProvider().get_tracer("t")
    f = TraceIdFilter()
    with tracer.start_as_current_span("s") as span:
        rec = logging.LogRecord("x", logging.INFO, "", 0, json.dumps({"event": "e"}), None, None)
        f.filter(rec)
        plain = logging.LogRecord("x", logging.INFO, "", 0, "not json", None, None)
        f.filter(plain)
    assert json.loads(rec.msg) == {
        "event": "e",
        "trace_id": f"{span.get_span_context().trace_id:032x}",
    }
    assert plain.msg == "not json"


def test_sampler_drops_background_polling_but_keeps_requests():
    from opentelemetry.sdk.trace.sampling import Decision
    from opentelemetry.trace import SpanKind

    from faultline_common.telemetry import DropBackgroundPolling

    s = DropBackgroundPolling()
    assert s.should_sample(None, 1, "SELECT", SpanKind.CLIENT).decision == Decision.DROP
    for kind in (SpanKind.SERVER, SpanKind.CONSUMER, SpanKind.PRODUCER, SpanKind.INTERNAL):
        assert s.should_sample(None, 1, "x", kind).decision == Decision.RECORD_AND_SAMPLE
    tenth = DropBackgroundPolling(0.1)
    kept = sum(
        tenth.should_sample(None, t * 0x9E3779B97F4A7C15 % 2**64, "x", SpanKind.SERVER).decision
        == Decision.RECORD_AND_SAMPLE
        for t in range(1, 2001)
    )
    assert 100 < kept < 300  # ~10% of 2000
