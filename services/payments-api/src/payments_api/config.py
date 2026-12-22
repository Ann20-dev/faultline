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
