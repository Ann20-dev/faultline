"""HTTP RED metrics (Rate, Errors, Duration) for payments-api, the SLO inputs.

`route` is the route TEMPLATE (/payments/{payment_id}), never the raw path:
raw paths contain ids, and every distinct label value is a new time series.
"""

import time

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

REQUESTS = Counter("faultline_http_requests_total", "HTTP requests", ["method", "route", "code"])
LATENCY = Histogram(
    "faultline_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2, 5),
)
SETTLE_SECONDS = Histogram(
    "faultline_payment_completion_seconds",
    "From accepted to final (SETTLED/FAILED)",
    ["status"],
    buckets=(0.5, 1, 2, 5, 10, 15, 20, 30, 60, 120),
)


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def red_metrics(request: Request, call_next):
        start = time.perf_counter()
        status = 500  # if the handler raises, it's a 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            path = getattr(route, "path", "unmatched")
            if path not in ("/metrics", "/healthz", "/readyz"):  # probes would drown the signal
                REQUESTS.labels(request.method, path, str(status)).inc()
                LATENCY.labels(request.method, path).observe(time.perf_counter() - start)

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
