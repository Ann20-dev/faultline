"""OpenTelemetry tracing, including ACROSS the message broker.

A trace normally breaks at a queue: the HTTP request ends, and some time later
a consumer starts unrelated work. To keep one trace per payment we carry the
W3C trace context (the `traceparent` header) the whole way:

  request span --(inject)--> outbox.trace_context column --> NATS message headers
  --(extract)--> consumer span --(inject)--> next outbox row --> ...

Tracing is OFF unless OTEL_EXPORTER_OTLP_ENDPOINT is set (tests, compose).
"""

import logging
import os

from opentelemetry import context, propagate, trace
from opentelemetry.sdk.trace.sampling import Decision, Sampler, SamplingResult, TraceIdRatioBased
from opentelemetry.trace import SpanKind

_tracer = trace.get_tracer("faultline")


def setup(service_name: str) -> bool:
    """Configure exporting if an OTLP endpoint is configured. Returns True if enabled."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return False
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased

    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}),
        sampler=ParentBased(
            root=DropBackgroundPolling(float(os.environ.get("FAULTLINE_TRACE_RATIO", "1.0")))
        ),
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))  # endpoint from env
    trace.set_tracer_provider(provider)
    AsyncPGInstrumentor().instrument()  # a span per SQL statement
    HTTPXClientInstrumentor().instrument()  # outgoing HTTP + traceparent header
    for handler in logging.getLogger().handlers:
        handler.addFilter(TraceIdFilter())
    return True


class DropBackgroundPolling(Sampler):
    """Root-span sampler: drop a trace that STARTS with a client call.

    A SQL query or HTTP call with no parent span is background polling (outbox
    relays, sweeper, reconciler) several times a second; it would bury the
    payment traces. Real work starts with a SERVER span (HTTP request) or a
    CONSUMER span (NATS message), and those are always kept. Children follow
    their parent's decision (ParentBased), so a kept trace is kept whole.
    """

    def __init__(self, ratio: float = 1.0):
        # Of the traces we keep, sample this fraction (by trace id: every service
        # makes the same choice for the same trace). Volume control: tracing
        # every payment at 5/s pinned Tempo's CPU on the laptop.
        self._ratio = TraceIdRatioBased(ratio)

    def should_sample(self, parent_context, trace_id, name, kind=None, attributes=None,
                      links=None, trace_state=None) -> SamplingResult:  # fmt: skip
        if kind == SpanKind.CLIENT:
            return SamplingResult(Decision.DROP)
        return self._ratio.should_sample(parent_context, trace_id, name, kind, attributes, links)

    def get_description(self) -> str:
        return "DropBackgroundPolling"


class TraceIdFilter(logging.Filter):
    """Adds "trace_id" to our JSON log lines, so a log line links to its trace
    (and a trace to its logs) in Grafana. Non-JSON lines are left alone."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = trace.get_current_span().get_span_context()
        msg = record.msg
        if ctx.is_valid and isinstance(msg, str) and msg.startswith("{") and msg.endswith("}"):
            record.msg = f'{msg[:-1]}, "trace_id": "{ctx.trace_id:032x}"}}'
            if msg == "{}":
                record.msg = f'{{"trace_id": "{ctx.trace_id:032x}"}}'
        return True


def inject() -> dict[str, str]:
    """The current trace context as headers, e.g. {'traceparent': '00-...'}."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def consumer_span(subject: str, headers: dict[str, str] | None):
    """Start a span for handling a message, as a child of the producer's span."""
    parent = propagate.extract(headers or {})
    return _tracer.start_as_current_span(
        f"consume {subject}",
        context=parent,
        kind=SpanKind.CONSUMER,
        attributes={"messaging.system": "nats", "messaging.destination.name": subject},
    )


def publish_span(subject: str, headers: dict[str, str] | None):
    """Span for the relay publishing an outbox row, continuing the row's trace."""
    parent = propagate.extract(headers or {}) if headers else context.get_current()
    return _tracer.start_as_current_span(
        f"publish {subject}", context=parent, kind=SpanKind.PRODUCER
    )
