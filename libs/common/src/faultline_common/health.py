"""Probe + metrics endpoint for worker processes (relays, consumers).

Lesson from the Phase 1 incident: a worker that can't reach NATS still shows
"Up". Kubernetes needs something to ask, so every worker serves:

  /healthz  LIVENESS:  is the main loop still turning? (no -> restart the pod)
  /readyz   READINESS: connected, and did real work succeed recently?
                       (no -> pod shows 0/1 READY; alerts can fire)
  /metrics  Prometheus metrics

Liveness and readiness are deliberately different: if NATS is down, restarting
every worker would not help (and would hide the real cause in CrashLoopBackOff
noise), so a broker outage makes workers NOT READY but leaves them running.

A plain asyncio server keeps the workers free of a web framework.
"""

import asyncio
import json
import time
from collections.abc import Callable

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest


class Health:
    def __init__(self, stall_after_s: float = 60, progress_within_s: float = 30):
        self.stall_after_s = stall_after_s
        self.progress_within_s = progress_within_s
        self.last_beat = time.monotonic()
        self.last_success: float | None = None
        self.checks: dict[str, Callable[[], bool]] = {}

    def beat(self) -> None:
        """Call on every loop iteration, success or not."""
        self.last_beat = time.monotonic()

    def success(self) -> None:
        """Call when an iteration did its job (even if there was nothing to do)."""
        self.last_success = time.monotonic()
        self.beat()

    def add_check(self, name: str, fn: Callable[[], bool]) -> None:
        self.checks[name] = fn

    def alive(self) -> bool:
        return time.monotonic() - self.last_beat < self.stall_after_s

    def readiness(self) -> dict[str, bool]:
        checks = {name: bool(fn()) for name, fn in self.checks.items()}
        checks["recent_progress"] = (
            self.last_success is not None
            and time.monotonic() - self.last_success < self.progress_within_s
        )
        return checks


async def serve(health: Health, port: int = 8080) -> asyncio.Server:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), 5)
            while (await asyncio.wait_for(reader.readline(), 5)) not in (b"\r\n", b"\n", b""):
                pass  # skip headers
            parts = request_line.split()
            path = parts[1].decode() if len(parts) > 1 else "/"
            ctype = "application/json"
            if path == "/healthz":
                ok = health.alive()
                body = json.dumps({"alive": ok}).encode()
            elif path == "/readyz":
                checks = health.readiness()
                ok = all(checks.values())
                body = json.dumps(checks).encode()
            elif path == "/metrics":
                ok, body, ctype = True, generate_latest(), CONTENT_TYPE_LATEST
            else:
                ok, body = None, b'{"error": "not found"}'
            status = (
                "200 OK" if ok else ("404 Not Found" if ok is None else "503 Service Unavailable")
            )
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        except (TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()

    return await asyncio.start_server(handle, "0.0.0.0", port)  # noqa: S104 (in-pod)
