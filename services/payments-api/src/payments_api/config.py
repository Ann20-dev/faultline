from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from environment variables (12-factor config). No secrets in code."""

    model_config = SettingsConfigDict(env_prefix="PAYMENTS_")

    database_url: str  # e.g. postgresql://payments:***@localhost:55432/payments
    nats_url: str = "nats://127.0.0.1:54222"
