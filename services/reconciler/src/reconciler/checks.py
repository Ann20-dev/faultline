"""The core promise, checked from the outside.

Three independent records must agree: our payments DB, our ledger, and the
provider's statement. This module only READS; it never repairs anything.
A reconciler that "fixes" data hides the bugs it exists to reveal.
"""

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import asyncpg

SUSPENSE = "system:suspense"
WINDOW = "24 hours"  # how far back we look (keeps every run cheap)

# Issue kinds. Every one of them means the core promise is broken (or at risk).
STUCK = "stuck"  # ACCEPTED/PROCESSING too long: possibly LOST
SETTLED_NOT_PAID_OUT = "settled_not_paid_out"
SETTLED_WRONG_AMOUNT = "settled_wrong_amount"
SETTLED_AND_REVERSED = "settled_and_reversed"  # paid twice, in effect
FAILED_NOT_REFUNDED = "failed_not_refunded"
FAILED_BUT_PAID_OUT = "failed_but_paid_out"
LEDGER_ORPHAN = "ledger_orphan"  # ledger moved money for a payment we don't know
PROVIDER_SUCCESS_WE_FAILED = "provider_success_we_failed"
PROVIDER_FAILED_WE_SETTLED = "provider_failed_we_settled"
SETTLED_UNKNOWN_TO_PROVIDER = "settled_unknown_to_provider"

ISSUE_KINDS = [
    STUCK, SETTLED_NOT_PAID_OUT, SETTLED_WRONG_AMOUNT, SETTLED_AND_REVERSED,
    FAILED_NOT_REFUNDED, FAILED_BUT_PAID_OUT, LEDGER_ORPHAN,
    PROVIDER_SUCCESS_WE_FAILED, PROVIDER_FAILED_WE_SETTLED, SETTLED_UNKNOWN_TO_PROVIDER,
]  # fmt: skip


@dataclass
class Report:
    ledger_total_minor: int = 0  # sum of ALL entries: must be 0
    unbalanced_transactions: int = 0  # must be 0
    suspense_minor: int = 0  # money in flight right now (fine if > 0 under load)
    payments_by_status: dict[str, int] = field(default_factory=dict)
    issues: Counter = field(default_factory=Counter)
    samples: list[dict] = field(default_factory=list)  # a few examples, for humans
    # Older than the provider's statement period: not checkable against it. Not
    # an issue, but visible, so a provider that keeps "forgetting" gets noticed.
    unverifiable_by_provider: int = 0

    @property
    def ok(self) -> bool:
        return (
            self.ledger_total_minor == 0
            and self.unbalanced_transactions == 0
            and sum(self.issues.values()) == 0
        )

    def flag(self, kind: str, payment_id, detail: str = "") -> None:
        self.issues[kind] += 1
        if len(self.samples) < 20:
            self.samples.append({"kind": kind, "payment_id": str(payment_id), "detail": detail})

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "ledger_total_minor": self.ledger_total_minor,
            "unbalanced_transactions": self.unbalanced_transactions,
            "suspense_minor": self.suspense_minor,
            "payments_by_status": self.payments_by_status,
            "issues": {k: self.issues.get(k, 0) for k in ISSUE_KINDS},
            "unverifiable_by_provider": self.unverifiable_by_provider,
            "samples": self.samples,
        }


async def reconcile(
    payments_db: asyncpg.Pool,
    ledger_db: asyncpg.Pool,
    statement: dict | None,
    grace_s: float = 30,
    stuck_after_s: float = 120,
) -> Report:
    r = Report()

    # 1. The ledger on its own: money is never created or destroyed.
    r.ledger_total_minor = await ledger_db.fetchval(
        "SELECT COALESCE(SUM(amount_minor), 0) FROM entries"
    )
    r.unbalanced_transactions = await ledger_db.fetchval(
        "SELECT count(*) FROM (SELECT transaction_id FROM entries"
        " GROUP BY transaction_id HAVING SUM(amount_minor) <> 0) t"
    )
    r.suspense_minor = await ledger_db.fetchval(
        "SELECT COALESCE(SUM(amount_minor), 0) FROM entries WHERE account_id = $1", SUSPENSE
    )

    # 2. Payments vs ledger.
    payments = await payments_db.fetch(
        f"""
        SELECT id, status, amount_minor, created_at,
               EXTRACT(EPOCH FROM now() - updated_at) AS since_update_s,
               EXTRACT(EPOCH FROM now() - created_at) AS age_s
        FROM payments WHERE created_at > now() - interval '{WINDOW}'
        """  # noqa: S608 (constant, not user input)
    )
    r.payments_by_status = dict(Counter(p["status"] for p in payments))

    # For each payment: how much each ledger step moved (the positive legs).
    moved: dict[uuid.UUID, dict[str, int]] = defaultdict(dict)
    for row in await ledger_db.fetch(
        f"""
        SELECT t.payment_id, t.step, SUM(e.amount_minor) FILTER (WHERE e.amount_minor > 0) AS moved
        FROM ledger_transactions t JOIN entries e ON e.transaction_id = t.id
        WHERE t.payment_id IS NOT NULL AND t.created_at > now() - interval '{WINDOW}'
        GROUP BY t.payment_id, t.step
        """  # noqa: S608
    ):
        moved[row["payment_id"]][row["step"]] = row["moved"]

    known = set()
    for p in payments:
        pid, amount = p["id"], p["amount_minor"]
        known.add(pid)
        steps = moved.get(pid, {})
        if p["status"] in ("ACCEPTED", "PROCESSING"):
            if p["age_s"] > stuck_after_s:
                r.flag(STUCK, pid, f"{p['status']} for {p['age_s']:.0f}s")
            continue
        if p["since_update_s"] < grace_s:
            continue  # just finished: the ledger may legitimately still be catching up
        if p["status"] == "SETTLED":
            if "SETTLE" not in steps:
                r.flag(SETTLED_NOT_PAID_OUT, pid)
            elif steps.get("RESERVE") != amount or steps["SETTLE"] != amount:
                r.flag(SETTLED_WRONG_AMOUNT, pid, f"amount {amount}, ledger {steps}")
            if "REVERSE" in steps:
                r.flag(SETTLED_AND_REVERSED, pid)
        elif p["status"] == "FAILED":
            if "SETTLE" in steps:
                r.flag(FAILED_BUT_PAID_OUT, pid)
            elif "RESERVE" in steps and "REVERSE" not in steps:
                r.flag(FAILED_NOT_REFUNDED, pid)

    for pid in moved.keys() - known:
        r.flag(LEDGER_ORPHAN, pid, str(moved[pid]))

    # 3. Payments vs the provider's statement.
    # The statement covers a period (`since` onwards): only judge payments inside it.
    if statement is not None:
        since = datetime.fromisoformat(statement["since"])
        provider = {uuid.UUID(c["payment_id"]): c for c in statement["charges"]}
        for p in payments:
            if p["since_update_s"] < grace_s:
                continue
            if p["created_at"] < since:
                r.unverifiable_by_provider += 1
                continue
            charge = provider.get(p["id"])
            if p["status"] == "SETTLED" and charge is None:
                r.flag(SETTLED_UNKNOWN_TO_PROVIDER, p["id"])
            elif charge and charge["status"] == "SUCCESS" and p["status"] == "FAILED":
                r.flag(PROVIDER_SUCCESS_WE_FAILED, p["id"])
            elif charge and charge["status"] == "FAILED" and p["status"] == "SETTLED":
                r.flag(PROVIDER_FAILED_WE_SETTLED, p["id"])

    return r
