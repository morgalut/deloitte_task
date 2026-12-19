"""The airport_reader role (migration 0004) reads the analytics schemas and nothing else."""
import psycopg
import pytest

from airport_intel.config import Settings

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def reader_dsn() -> str:
    dsn = Settings().database_readonly_url.replace("+psycopg", "")
    try:
        psycopg.connect(dsn, connect_timeout=3).close()
    except psycopg.Error as e:
        pytest.skip(f"no reader connection (run `uv run alembic upgrade head`): {type(e).__name__}")
    return dsn


def _fails(dsn: str, sql: str, *, read_only_off: bool = False) -> None:
    """The statement is refused for lack of privilege, even with the role's read-only default switched off."""
    # autocommit: each statement is its own transaction, so the SET applies to the next one.
    with psycopg.connect(dsn, connect_timeout=3, autocommit=True) as c:
        if read_only_off:
            c.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute(sql)


@pytest.mark.parametrize("table", ["core.flight_segment_month", "analytics.snapshot", "core.airport",
                                   "knowledge.fact", "raw.ingest_run", "analytics.snapshot_ingest"])
def test_reader_can_select(reader_dsn, table):
    with psycopg.connect(reader_dsn, connect_timeout=3) as c:
        c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchall()


def test_role_defaults(reader_dsn):
    with psycopg.connect(reader_dsn, connect_timeout=3) as c:
        assert c.execute("SHOW default_transaction_read_only").fetchone()[0] == "on"
        assert c.execute("SHOW statement_timeout").fetchone()[0] == "15s"
        row = c.execute("SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user")
        assert row.fetchone() == (False, False, False)


@pytest.mark.parametrize("table", ["agent.run", "observability.run_event"])
def test_reader_cannot_read_agent_or_observability(reader_dsn, table):
    _fails(reader_dsn, f"SELECT 1 FROM {table} LIMIT 1")


@pytest.mark.parametrize("sql", [
    "INSERT INTO analytics.snapshot SELECT * FROM analytics.snapshot LIMIT 0",
    "UPDATE analytics.snapshot SET is_current = is_current WHERE false",
    "DELETE FROM core.flight_segment_month WHERE false",
    "TRUNCATE core.airport",
    "INSERT INTO agent.run SELECT * FROM agent.run LIMIT 0",
    "DELETE FROM observability.run_event WHERE false",
    "CREATE TABLE core.reader_probe (x int)",
    "CREATE TABLE analytics.reader_probe (x int)",
    "CREATE TABLE public.reader_probe (x int)",
    "CREATE TABLE agent.reader_probe (x int)",
    "CREATE SCHEMA reader_probe",
])
def test_reader_cannot_write(reader_dsn, sql):
    _fails(reader_dsn, sql, read_only_off=True)


def test_every_connection_of_the_api_has_its_limits():
    """Set by the app itself, because a connection pooler may not pass on startup options."""
    from airport_intel.bootstrap import _engine

    for url, timeout_ms, read_only in ((Settings().database_url, 15000, False),
                                       (Settings().database_query_url, 3000, True)):
        engine = _engine(url, timeout_ms=timeout_ms, read_only=read_only)
        with engine.connect() as c:
            assert c.exec_driver_sql("SHOW statement_timeout").scalar() == f"{timeout_ms // 1000}s"
            c.rollback()  # the limits outlive a rollback
            shown = c.exec_driver_sql("SHOW default_transaction_read_only").scalar()
            assert shown == ("on" if read_only else "off")
        engine.dispose()
