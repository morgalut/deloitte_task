"""The airport_query role and its three views (migration 0007), and query tables against the older analyses."""
from datetime import date
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import create_engine, text

from airport_intel.application.query import QueryChoice, query_table
from airport_intel.config import Settings
from airport_intel.domain.errors import AnalysisError
from airport_intel.infrastructure.database import postgres_repository
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository

pytestmark = pytest.mark.db
START, END = date(2025, 1, 1), date(2026, 1, 1)


@pytest.fixture(scope="module")
def query_dsn() -> str:
    dsn = Settings().database_query_url.replace("+psycopg", "")
    try:
        psycopg.connect(dsn, connect_timeout=3).close()
    except psycopg.Error as e:
        pytest.skip(f"no query connection (run `uv run alembic upgrade head`): {type(e).__name__}")
    return dsn


@pytest.fixture(scope="module")
def repo(query_dsn):
    s = Settings()
    engines = [create_engine(s.database_readonly_url), create_engine(s.database_query_url)]
    yield PostgresAnalyticsRepository(*engines)
    for e in engines:
        e.dispose()


def run(repo, snapshot, airports=(), region=None, **choice):
    return query_table(repo, snapshot_id=UUID(snapshot), choice=QueryChoice(**choice), airport_codes=list(airports),
                       region=region, start=START, end_exclusive=END)


@pytest.mark.parametrize("view", ["airport_monthly", "route_monthly", "delay_monthly"])
def test_role_reads_the_views(query_dsn, view):
    with psycopg.connect(query_dsn) as c:
        c.execute(f"SELECT * FROM analytics.{view} WHERE snapshot_id = %s", (UUID(int=0),)).fetchall()
        assert c.execute("SHOW statement_timeout").fetchone()[0] == "3s"


@pytest.mark.parametrize("sql", [
    "SELECT 1 FROM core.airport", "SELECT 1 FROM core.flight_ontime", "SELECT 1 FROM raw.ingest_run",
    "SELECT 1 FROM analytics.snapshot", "SELECT 1 FROM agent.run", "DELETE FROM core.airport",
    "CREATE TABLE analytics.probe (x int)", "CREATE TABLE public.probe (x int)"])
def test_role_can_do_nothing_else(query_dsn, sql):
    with psycopg.connect(query_dsn, autocommit=True) as c:
        c.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute(sql)


@pytest.mark.snapshot
def test_traffic_matches_the_monthly_analysis(repo, snapshot):
    sfo = repo.get_airport("SFO")
    months = repo.monthly_traffic(UUID(snapshot), [sfo.airport_id], START, END)
    r = run(repo, snapshot, ["sfo"], subject="traffic", dimensions=["month"], limit=12,
            metrics=["passengers", "seat_occupancy"])
    assert [row["passengers"] for row in r.table.rows] == [m.passengers for m in months]
    assert r.table.rows[0]["month"] == "Jan 2025" and r.chart.type == "line"
    for row, m in zip(r.table.rows, months, strict=True):
        assert type(row["seats"]) is int and type(row["seat_occupancy"]) is float
        assert row["seat_occupancy"] == pytest.approx(m.passengers / m.seats)


@pytest.mark.snapshot
@pytest.mark.parametrize("movement", ["departure", "arrival"])
def test_delays_match_the_punctuality_analysis(repo, snapshot, movement):
    lax = repo.get_airport("LAX")
    p = repo.punctuality(UUID(snapshot), [lax.airport_id], START, END, movement)[lax.airport_id]
    row = run(repo, snapshot, ["LAX"], subject="delays", dimensions=["airport"], movement=movement,
              metrics=["delay_rate", "average_delay", "cancellation_rate"]).table.rows[0]
    with repo._engine.connect() as c:
        side, flag = ("origin_id", "dep_del15") if movement == "departure" else ("dest_id", "arr_del15")
        eligible, delayed = c.execute(text(f"""SELECT count(*), sum({flag}) FROM core.flight_ontime
            WHERE {side} = :a AND flight_date >= :s AND flight_date < :e AND NOT cancelled AND NOT diverted
              AND {flag} IS NOT NULL AND ingest_id IN (
                SELECT ingest_id FROM analytics.snapshot_ingest WHERE snapshot_id = :sid)"""),
            {"a": lax.airport_id, "s": START, "e": END, "sid": snapshot}).one()
    assert row["flights"] == p.reported and row["eligible_flights"] == eligible < p.reported
    assert row["delay_rate"] == pytest.approx(int(delayed) / eligible)
    assert row["cancellation_rate"] == pytest.approx(p.cancelled / p.reported)


@pytest.mark.snapshot
def test_heaviest_tables_stay_inside_the_timeout(repo, snapshot):
    for choice in ({"subject": "delays", "dimensions": ["airport", "month"], "metrics": ["delay_rate"]},
                   {"subject": "routes", "dimensions": ["destination", "month"], "metrics": ["passengers"],
                    "service": "all_reported"}):
        assert len(run(repo, snapshot, **choice, limit=50).table.rows) == 50


@pytest.mark.snapshot
def test_missing_rates_sort_last_in_both_directions(repo, snapshot):
    for descending in (True, False):
        r = run(repo, snapshot, subject="traffic", dimensions=["airport"], metrics=["seat_occupancy"],
                service="all_reported", descending=descending, limit=50)
        assert r.table.rows[0]["seat_occupancy"] is not None


def test_a_timeout_is_explained(repo, snapshot, monkeypatch):
    monkeypatch.setattr(postgres_repository, "compile_query", lambda spec, sid: ("SELECT pg_sleep(10)", {}))
    with pytest.raises(AnalysisError, match="too long"):
        run(repo, snapshot, ["SFO"], subject="traffic", dimensions=["airport"], metrics=["seats"])


def test_without_the_query_connection_nothing_runs(snapshot):
    repo = PostgresAnalyticsRepository(create_engine(Settings().database_readonly_url))
    with pytest.raises(RuntimeError):
        run(repo, snapshot, ["SFO"], subject="traffic", dimensions=["airport"], metrics=["seats"])
