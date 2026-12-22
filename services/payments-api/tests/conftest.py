"""Integration tests run against a REAL Postgres (from docker compose).

Mocks would hide exactly the bugs we care about: races, constraints and
transactions only behave honestly in a real database.
"""

import os

import httpx
import pytest
from asgi_lifespan import LifespanManager

from payments_api.main import app


@pytest.fixture(scope="session")
async def client():
    if "PAYMENTS_DATABASE_URL" not in os.environ:
        pytest.skip("PAYMENTS_DATABASE_URL not set; run tests via `make test`")
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


@pytest.fixture
async def db(client):
    """Direct DB access for assertions. Empties tables before each test."""
    pool = app.state.pool
    await pool.execute("TRUNCATE payments, outbox")
    return pool
