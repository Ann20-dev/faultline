"""Prometheus metrics shared by every service. Names start with faultline_.

Labels are kept low-cardinality (subject, outcome): never put payment ids or
user ids in labels, every distinct value becomes a separate time series.
"""

from prometheus_client import Counter, Gauge, Histogram

# --- outbox relay (the Phase 1 incident: this would have paged within a minute)
OUTBOX_PUBLISHED = Counter("faultline_outbox_published_total", "Events published by the relay")
OUTBOX_PENDING = Gauge("faultline_outbox_pending", "Events waiting in the outbox")
OUTBOX_OLDEST_AGE = Gauge(
    "faultline_outbox_oldest_age_seconds", "Age of the oldest unpublished event (0 if none)"
)
RELAY_ERRORS = Counter("faultline_relay_errors_total", "Failed relay iterations")

# --- event consumers
EVENTS_HANDLED = Counter(
    "faultline_events_handled_total", "Events handled and acked", ["subject", "outcome"]
)
EVENT_ERRORS = Counter(
    "faultline_event_errors_total", "Events that failed and will be retried", ["subject"]
)
EVENT_SECONDS = Histogram(
    "faultline_event_handle_seconds",
    "Time to handle one event",
    ["subject"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
