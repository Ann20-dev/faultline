# 0003. Raw SQL with asyncpg instead of an ORM

- **Status:** accepted
- **Date:** 2026-12-23

## Context
The correctness of FaultLine lives in a handful of SQL statements (`ON CONFLICT`,
`FOR UPDATE`, conditional `UPDATE ... WHERE status IN`, deferred triggers).
These must be easy to read, review and explain.

## Decision
Use asyncpg directly with plain SQL, and numbered `.sql` migration files applied
by a small migrator guarded by a Postgres advisory lock.

## Alternatives considered
- **SQLAlchemy 2 + Alembic**: portable and powerful, but hides the exact SQL
  that the reliability guarantees depend on.
- **Django ORM**: a full framework; wrong shape for small async services.

## Consequences
- What runs against the DB is exactly what is in the code.
- No ORM conveniences; queries are written by hand.
- Migrations are forward-only; a bad migration is fixed with a new one.
