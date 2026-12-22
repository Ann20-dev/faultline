import os

import pytest

from faultline_common.db import create_pool, migrate


@pytest.fixture(scope="session")
async def ledger_pool():
    if "LEDGER_DATABASE_URL" not in os.environ:
        pytest.skip("LEDGER_DATABASE_URL not set; run tests via `make test`")
    pool = await create_pool(os.environ["LEDGER_DATABASE_URL"], max_size=20)
    await migrate(pool, "ledger_worker.migrations")
    yield pool
    await pool.close()


@pytest.fixture
async def ledger(ledger_pool):
    """Empty ledger (system accounts kept). TRUNCATE skips the append-only row trigger."""
    await ledger_pool.execute("TRUNCATE entries, ledger_transactions, processed_events, outbox")
    await ledger_pool.execute("DELETE FROM accounts WHERE kind <> 'SYSTEM'")
    return ledger_pool
