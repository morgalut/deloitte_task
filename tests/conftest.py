import psycopg
import pytest

from airport_intel.config import Settings


@pytest.fixture(scope="session")
def dsn() -> str:
    return Settings().database_url.replace("+psycopg", "")


@pytest.fixture(scope="session")
def snapshot(dsn) -> str:
    """The current snapshot id; tests that need real data are skipped when nothing is ingested."""
    try:
        with psycopg.connect(dsn, connect_timeout=3) as c:
            row = c.execute("SELECT snapshot_id FROM analytics.snapshot WHERE is_current").fetchone()
    except psycopg.Error as e:
        pytest.skip(f"no database: {type(e).__name__}")
    if not row:
        pytest.skip("no snapshot: run `uv run python -m scripts.ingest`")
    return str(row[0])
