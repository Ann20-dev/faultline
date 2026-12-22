"""Database pool and a tiny SQL migrator, shared by every service.

Why our own migrator and not Alembic? Plain numbered .sql files are easy to
read and review. The one subtle part is concurrency: in Kubernetes, 3
replicas may start at once and all try to migrate. A Postgres *advisory lock*
makes them take turns, so each migration runs exactly once.
"""

from importlib import resources

import asyncpg

MIGRATION_LOCK_ID = 727_001  # any constant; all replicas must use the same one


async def create_pool(dsn: str, max_size: int = 10) -> asyncpg.Pool:
    return await asyncpg.create_pool(dsn, min_size=1, max_size=max_size, command_timeout=10)


async def migrate(pool: asyncpg.Pool, package: str) -> list[str]:
    """Apply the not-yet-applied .sql files in `package` (e.g. 'ledger_worker.migrations')."""
    files = sorted(
        (f for f in resources.files(package).iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    applied_now: list[str] = []
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_ID)
        try:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
            for f in files:
                if f.name in done:
                    continue
                async with conn.transaction():  # a migration applies fully or not at all
                    await conn.execute(f.read_text())
                    await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", f.name)
                applied_now.append(f.name)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_ID)
    return applied_now
