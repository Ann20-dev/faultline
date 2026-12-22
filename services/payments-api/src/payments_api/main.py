from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from faultline_common.db import create_pool, migrate
from payments_api.config import Settings
from payments_api.models import PaymentRequest
from payments_api.payments import accept_payment


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    app.state.pool = await create_pool(settings.database_url)
    await migrate(app.state.pool, "payments_api.migrations")
    yield
    await app.state.pool.close()


app = FastAPI(title="payments-api", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    """Liveness: the process is up. Must NOT check dependencies (see Phase 3)."""
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(request: Request):
    """Readiness: can we serve traffic? Needs the database."""
    try:
        await request.app.state.pool.fetchval("SELECT 1")
    except Exception:
        return JSONResponse({"status": "db unavailable"}, status_code=503)
    return {"status": "ready"}


@app.post("/payments")
async def create_payment(
    body: PaymentRequest,
    request: Request,
    idempotency_key: Annotated[str, Header(min_length=8, max_length=128)],
):
    status_code, payload, replayed = await accept_payment(
        request.app.state.pool, idempotency_key, body
    )
    headers = {"Idempotent-Replayed": "true"} if replayed else {}
    return JSONResponse(payload, status_code=status_code, headers=headers)
