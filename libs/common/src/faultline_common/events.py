"""The PAYMENTS JetStream stream: one definition, used by producers and consumers."""

from nats.js import JetStreamContext
from nats.js.api import StorageType, StreamConfig
from nats.js.errors import BadRequestError

STREAM = "PAYMENTS"
DUPLICATE_WINDOW_S = 600  # 10 min: longer than any realistic relay restart

SUBJECT_ACCEPTED = "payments.accepted"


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
