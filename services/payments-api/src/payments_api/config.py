from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from environment variables (12-factor config). No secrets in code."""

    model_config = SettingsConfigDict(env_prefix="PAYMENTS_")

    database_url: str  # e.g. postgresql://payments:***@localhost:55432/payments
    nats_url: str = "nats://127.0.0.1:54222"
    provider_secret: str  # shared HMAC secret for provider callbacks
    provider_url: str = "http://127.0.0.1:8002"
    # Where the provider should send callbacks (our own public URL).
    callback_url: str = "http://127.0.0.1:8001/callbacks/provider"
    # A payment PROCESSING for longer than this gets checked with the provider.
    sweep_after_s: float = 15.0
    # CHAOS HOOK for `make bad-deploy` (Phase 6): makes THIS version bad on purpose
    # so the canary analysis has something to catch. Empty = off. Never set in
    # prod (Phase 9 adds a Kyverno policy that rejects it outside kind).
    #   errors  -> 30% of POST /payments answer 503 (before any write: nothing is lost)
    #   latency -> +600 ms on POST /payments
    #   ledger  -> the event tells the ledger amount+1: every request "succeeds";
    #              only the reconciler can see it (the dangerous kind of bug)
    inject_fault: Literal["", "errors", "latency", "ledger"] = ""
