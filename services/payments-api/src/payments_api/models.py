import hashlib
import json

from pydantic import BaseModel, Field


class PaymentRequest(BaseModel):
    payer: str = Field(min_length=1, max_length=64)
    payee: str = Field(min_length=1, max_length=64)
    amount_minor: int = Field(gt=0, le=100_000_000)  # max 1,000,000.00 KES
    currency: str = Field(default="KES", pattern="^KES$")

    def fingerprint(self) -> str:
        """Stable hash of the request body (sorted keys => same body, same hash)."""
        canonical = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()
