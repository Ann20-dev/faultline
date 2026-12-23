# 0004. Enforce ledger invariants in the database

- **Status:** accepted
- **Date:** 2026-12-23

## Context
"The ledger always balances" must hold even if application code has a bug or an
engineer runs SQL by hand.

## Decision
Postgres enforces it: a deferred constraint trigger rejects any transaction whose
entries don't sum to 0 at commit; triggers make `entries` append-only;
`UNIQUE (payment_id, step)` stops double posting. An independent, read-only
reconciler re-checks everything from outside and exports metrics.

## Alternatives considered
- **Checks in application code only**: one bug or one manual query breaks it.
- **Event-sourced ledger without DB constraints**: flexible, but invariants
  then depend entirely on code.

## Consequences
- Bugs surface as failed transactions (loud), not silent imbalances.
- Balance = `SUM(entries)` gets slower as history grows; a cached balance
  column checked by the reconciler is the scaling path.
