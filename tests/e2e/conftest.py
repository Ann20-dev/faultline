import os

import pytest
from harness import running_system


@pytest.fixture
async def system():
    if "LEDGER_DATABASE_URL" not in os.environ:
        pytest.skip("run via `make test`")
    async with running_system() as s:
        yield s
