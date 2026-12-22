"""The PAYMENTS JetStream stream and its subjects: one definition for everyone."""

from nats.js import JetStreamContext
from nats.js.api import StorageType, StreamConfig
from nats.js.errors import BadRequestError

STREAM = "PAYMENTS"
DUPLICATE_WINDOW_S = 600  # 10 min: longer than any realistic relay restart

# Published by payments-api
SUBJECT_ACCEPTED = "payments.accepted"  # customer asked to pay; ledger should reserve
SUBJECT_SETTLED = "payments.settled"  # provider confirmed; ledger should pay the payee
SUBJECT_FAILED = "payments.failed"  # provider declined; ledger should refund the payer
# Published by ledger-worker
SUBJECT_RESERVED = "payments.reserved"  # money is held in suspense; go charge the provider
SUBJECT_REJECTED = "payments.rejected"  # not enough money; payment fails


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
