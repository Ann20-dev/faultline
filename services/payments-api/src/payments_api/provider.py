"""HTTP client for the mobile-money provider."""

import uuid

import httpx


class ProviderError(Exception):
    """The provider didn't accept the request (down, 5xx). Retry later."""


class ProviderClient:
    def __init__(self, http: httpx.AsyncClient, callback_url: str):
        self.http = http
        self.callback_url = callback_url

    async def charge(self, payment_id: uuid.UUID, amount_minor: int, payer: str) -> dict:
        """Ask the provider to charge. Idempotent on payment_id, so retries are safe."""
        try:
            r = await self.http.post(
                "/charges",
                json={
                    "payment_id": str(payment_id),
                    "amount_minor": amount_minor,
                    "payer": payer,
                    "callback_url": self.callback_url,
                },
            )
        except httpx.HTTPError as exc:
            raise ProviderError(repr(exc)) from exc
        if r.status_code not in (200, 202):
            raise ProviderError(f"charge: HTTP {r.status_code}")
        return r.json()

    async def get_charge(self, payment_id: uuid.UUID) -> dict | None:
        """The provider's view of a charge, or None if it never received it."""
        try:
            r = await self.http.get(f"/charges/{payment_id}")
        except httpx.HTTPError as exc:
            raise ProviderError(repr(exc)) from exc
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise ProviderError(f"get_charge: HTTP {r.status_code}")
        return r.json()
