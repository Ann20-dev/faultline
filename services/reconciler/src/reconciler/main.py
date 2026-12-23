"""reconciler service: runs the checks on a loop and exports Prometheus metrics.

GET /metrics  for Prometheus (Phase 5) and Argo Rollouts analysis (Phase 6)
GET /report   the latest report as JSON (for humans and the gameday report)
"""

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, Gauge, Histogram, generate_latest
from pydantic_settings import BaseSettings, SettingsConfigDict

from faultline_common import telemetry
from faultline_common.db import create_pool
from reconciler.checks import ISSUE_KINDS, Report, reconcile

log = logging.getLogger("reconciler")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RECONCILER_")
    payments_database_url: str
    ledger_database_url: str
    provider_url: str = "http://127.0.0.1:8002"
    interval_s: float = 10
    grace_s: float = 30
    stuck_after_s: float = 120


CORE_PROMISE_OK = Gauge("faultline_core_promise_ok", "1 if every reconciliation check passed")
LEDGER_TOTAL = Gauge("faultline_ledger_total_minor", "Sum of all ledger entries; must be 0")
UNBALANCED = Gauge("faultline_ledger_unbalanced_transactions", "Must be 0")
SUSPENSE = Gauge("faultline_ledger_suspense_minor", "Money currently in flight")
ISSUES = Gauge("faultline_reconciler_issues", "Payments failing a check", ["kind"])
BY_STATUS = Gauge("faultline_payments", "Payments in the window, by status", ["status"])
PROVIDER_UP = Gauge("faultline_reconciler_provider_reachable", "1 if /settlements was readable")
UNVERIFIABLE = Gauge(
    "faultline_reconciler_unverifiable_by_provider",
    "Payments older than the provider's statement period (not checkable)",
)
LAST_SUCCESS = Gauge("faultline_reconciler_last_success_timestamp_seconds", "Unix time")
DURATION = Histogram("faultline_reconciler_run_seconds", "Time for one reconciliation run")


def export(report: Report, provider_ok: bool) -> None:
    CORE_PROMISE_OK.set(1 if report.ok else 0)
    LEDGER_TOTAL.set(report.ledger_total_minor)
    UNBALANCED.set(report.unbalanced_transactions)
    SUSPENSE.set(report.suspense_minor)
    for kind in ISSUE_KINDS:
        ISSUES.labels(kind).set(report.issues.get(kind, 0))
    for status in ("ACCEPTED", "PROCESSING", "SETTLED", "FAILED"):
        BY_STATUS.labels(status).set(report.payments_by_status.get(status, 0))
    UNVERIFIABLE.set(report.unverifiable_by_provider)
    PROVIDER_UP.set(1 if provider_ok else 0)
    LAST_SUCCESS.set(time.time())


async def fetch_provider(http: httpx.AsyncClient) -> dict | None:
    try:
        r = await http.get("/settlements")
        r.raise_for_status()
        return r.json()
    except httpx.HTTPError:
        return None  # provider down: skip that comparison, still check the ledger


async def loop(app: FastAPI, s: Settings) -> None:
    while True:
        try:
            with DURATION.time():
                charges = await fetch_provider(app.state.http)
                report = await reconcile(
                    app.state.payments_db, app.state.ledger_db, charges, s.grace_s, s.stuck_after_s
                )
            export(report, charges is not None)
            app.state.report = report.as_dict()
            if not report.ok:
                log.warning(json.dumps({"event": "reconcile.violation", **app.state.report}))
        except Exception as exc:  # a DB blip: keep the old numbers, LAST_SUCCESS goes stale
            log.warning(json.dumps({"event": "reconcile.error", "error": repr(exc)}))
        await asyncio.sleep(s.interval_s)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    telemetry.setup("reconciler")
    s = Settings()
    app.state.payments_db = await create_pool(s.payments_database_url, max_size=2)
    app.state.ledger_db = await create_pool(s.ledger_database_url, max_size=2)
    app.state.report = None
    async with httpx.AsyncClient(base_url=s.provider_url, timeout=5) as http:
        app.state.http = http
        task = asyncio.create_task(loop(app, s))
        yield
        task.cancel()
    await app.state.payments_db.close()
    await app.state.ledger_db.close()


app = FastAPI(title="reconciler", lifespan=lifespan)


@app.get("/metrics")
async def metrics():
    """Prometheus text format. A plain route (no redirect to /metrics/)."""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/report")
async def report():
    return app.state.report or {"status": "no run yet"}
