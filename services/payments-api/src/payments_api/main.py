import asyncio
import random
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from faultline_common import telemetry
from faultline_common.db import create_pool, migrate
from faultline_common.signing import HEADER, verify
from payments_api import observability
from payments_api.config import Settings
from payments_api.lifecycle import PROVIDER_STATUS, Result, finalize
from payments_api.models import PaymentRequest
from payments_api.payments import accept_payment


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    app.state.settings = settings
    app.state.pool = await create_pool(settings.database_url)
    await migrate(app.state.pool, "payments_api.migrations")
    yield
    await app.state.pool.close()


app = FastAPI(title="payments-api", lifespan=lifespan)
observability.install(app)
if telemetry.setup("payments-api"):
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")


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


@app.get("/payments/{payment_id}")
async def get_payment(payment_id: uuid.UUID, request: Request):
    row = await request.app.state.pool.fetchrow(
        "SELECT id, status, payer, payee, amount_minor, currency, provider_ref, failure_reason"
        " FROM payments WHERE id = $1",
        payment_id,
    )
    if row is None:
        raise HTTPException(404, "unknown payment")
    return {**dict(row), "id": str(row["id"])}


class ProviderCallback(BaseModel):
    payment_id: uuid.UUID
    provider_ref: str
    status: Literal["SUCCESS", "FAILED"]
    reason: str | None = None


@app.post("/callbacks/provider")
async def provider_callback(request: Request):
    # Verify the signature over the RAW bytes, before parsing anything:
    # re-serialising parsed JSON could change the bytes and break the check.
    raw = await request.body()
    if not verify(request.app.state.settings.provider_secret, raw, request.headers.get(HEADER)):
        raise HTTPException(401, "bad signature")
    cb = ProviderCallback.model_validate_json(raw)
    result = await finalize(
        request.app.state.pool,
        cb.payment_id,
        PROVIDER_STATUS[cb.status],
        cb.provider_ref,
        cb.reason,
    )
    if result == Result.UNKNOWN_PAYMENT:
        raise HTTPException(404, "unknown payment")
    # 200 even for DUPLICATE/CONFLICT: the provider did its job, stop retrying.
    return {"result": result}


@app.post("/payments")
async def create_payment(
    body: PaymentRequest,
    request: Request,
    idempotency_key: Annotated[str, Header(min_length=8, max_length=128)],
):
    fault = request.app.state.settings.inject_fault
    if fault == "errors" and random.random() < 0.3:  # noqa: S311 (chaos, not crypto)
        return JSONResponse({"error": "injected fault"}, status_code=503)
    if fault == "latency":
        await asyncio.sleep(0.6)
    status_code, payload, replayed = await accept_payment(
        request.app.state.pool, idempotency_key, body, ledger_skew=1 if fault == "ledger" else 0
    )
    headers = {"Idempotent-Replayed": "true"} if replayed else {}
    return JSONResponse(payload, status_code=status_code, headers=headers)
