"""provider-sim: a fake mobile-money network that misbehaves on purpose.

Real providers are slow, sometimes down, sometimes send a callback twice, and
sometimes never send it. Every one of those is a knob here, so tests and
game days can turn them on:

  PUT /admin/config  {"duplicate_callback_rate": 0.5, "outage": true, ...}

State is kept in memory (it's a simulator, single replica). /settlements is
the provider's "statement", which the reconciler compares with our records.
"""

import asyncio
import json
import os
import random
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from faultline_common import telemetry
from faultline_common.signing import HEADER, sign

# send_callback(url, body, signature) -> HTTP status code. Swappable in tests.
SendCallback = Callable[[str, bytes, str], Awaitable[int]]


class SimConfig(BaseModel):
    min_delay_ms: int = Field(default=50, ge=0)
    max_delay_ms: int = Field(default=300, ge=0)
    decline_rate: float = Field(default=0.0, ge=0, le=1)  # charge processed, but FAILED
    error_rate: float = Field(default=0.0, ge=0, le=1)  # POST /charges answers 500
    duplicate_callback_rate: float = Field(default=0.0, ge=0, le=1)
    lost_callback_rate: float = Field(default=0.0, ge=0, le=1)  # callback never sent
    outage: bool = False  # everything answers 503
    seed: int | None = None  # set for reproducible runs


class ChargeRequest(BaseModel):
    payment_id: uuid.UUID
    amount_minor: int = Field(gt=0)
    payer: str
    callback_url: str


class Sim:
    def __init__(self, secret: str, send_callback: SendCallback):
        self.secret = secret
        self.send_callback = send_callback
        self.reset()

    def reset(self, config: SimConfig | None = None) -> None:
        self.config = config or SimConfig()
        self.rng = random.Random(self.config.seed)  # noqa: S311 (simulation, not crypto)
        self.charges: dict[str, dict] = {}
        # The statement only covers charges since this moment (state is in memory,
        # so a restart starts a new statement). The reconciler needs to know that.
        self.since = datetime.now(UTC)
        self.stats = {"callbacks_sent": 0, "duplicates_sent": 0, "callbacks_lost": 0}
        # asyncio only keeps WEAK references to tasks: without this set, a
        # pending callback task could be garbage-collected and silently vanish.
        self.tasks: set[asyncio.Task] = set()

    def chance(self, rate: float) -> bool:
        return self.rng.random() < rate

    async def complete(self, payment_id: str, callback_url: str) -> None:
        cfg = self.config
        await asyncio.sleep(
            self.rng.randint(cfg.min_delay_ms, max(cfg.min_delay_ms, cfg.max_delay_ms)) / 1000
        )
        charge = self.charges[payment_id]
        declined = self.chance(cfg.decline_rate)
        charge["status"] = "FAILED" if declined else "SUCCESS"
        charge["reason"] = "DECLINED_BY_PROVIDER" if declined else None
        charge["completed_at"] = datetime.now(UTC).isoformat()

        if self.chance(cfg.lost_callback_rate):
            self.stats["callbacks_lost"] += 1
            return
        body = json.dumps(
            {k: charge[k] for k in ("payment_id", "provider_ref", "status", "reason")}
        ).encode()
        await self.deliver(callback_url, body)
        if self.chance(cfg.duplicate_callback_rate):
            self.stats["duplicates_sent"] += 1
            await self.deliver(callback_url, body)

    async def deliver(self, url: str, body: bytes) -> None:
        """Like real providers: retry a few times on failure, then give up."""
        for attempt in range(4):
            try:
                if 200 <= await self.send_callback(url, body, sign(self.secret, body)) < 300:
                    self.stats["callbacks_sent"] += 1
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2 * 2**attempt)


def create_app(send_callback: SendCallback | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(timeout=5) as http:

            async def http_send(url: str, body: bytes, signature: str) -> int:
                r = await http.post(
                    url,
                    content=body,
                    headers={"Content-Type": "application/json", HEADER: signature},
                )
                return r.status_code

            app.state.sim = Sim(os.environ["PROVIDER_CALLBACK_SECRET"], send_callback or http_send)
            yield

    app = FastAPI(title="provider-sim", lifespan=lifespan)

    def sim() -> Sim:
        return app.state.sim

    def check_outage() -> None:
        if sim().config.outage:
            raise HTTPException(503, "provider outage (simulated)")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.post("/charges", status_code=202)
    async def create_charge(req: ChargeRequest, response: Response):
        check_outage()
        s = sim()
        if s.chance(s.config.error_rate):
            raise HTTPException(500, "provider internal error (simulated)")
        key = str(req.payment_id)
        if key in s.charges:  # idempotent on payment_id, like real providers
            response.status_code = 200
            return s.charges[key]
        s.charges[key] = {
            "payment_id": key,
            "provider_ref": f"MPX{uuid.uuid4().hex[:10].upper()}",
            "amount_minor": req.amount_minor,
            "payer": req.payer,
            "status": "PENDING",
            "reason": None,
            "created_at": datetime.now(UTC).isoformat(),
            "completed_at": None,
        }
        task = asyncio.create_task(s.complete(key, req.callback_url))
        s.tasks.add(task)
        task.add_done_callback(s.tasks.discard)
        return s.charges[key]

    @app.get("/charges/{payment_id}")
    async def get_charge(payment_id: uuid.UUID):
        check_outage()
        charge = sim().charges.get(str(payment_id))
        if charge is None:
            raise HTTPException(404, "unknown charge")
        return charge

    @app.get("/settlements")
    async def settlements():
        """The provider's statement: every charge since `since`, for reconciliation.

        Like a real settlement file, it covers a PERIOD. Payments older than
        that period can't be checked against it (and must not be flagged).
        """
        return {"since": sim().since.isoformat(), "charges": list(sim().charges.values())}

    @app.get("/admin/config")
    async def get_config():
        return sim().config

    @app.put("/admin/config")
    async def put_config(config: SimConfig):
        s = sim()
        s.config = config
        if config.seed is not None:
            s.rng = random.Random(config.seed)  # noqa: S311
        return config

    @app.post("/admin/reset")
    async def reset():
        sim().reset()
        return {"status": "reset"}

    @app.get("/admin/stats")
    async def stats():
        s = sim()
        return {**s.stats, "charges": len(s.charges), "pending_tasks": len(s.tasks)}

    return app


app = create_app()
if telemetry.setup("provider-sim"):
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz")
