"""The three step 5 analyses on the real snapshot. Gold values were measured independently (design 16.2)."""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine

from airport_intel.application.compare_airports import compare_airports
from airport_intel.application.demand_analysis import analyze_demand
from airport_intel.application.rank_airports import rank_airports
from airport_intel.config import Settings
from airport_intel.domain.errors import AnalysisError, PeriodNotCovered, UnknownAirport
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository

pytestmark = pytest.mark.snapshot
YEAR = dict(start=date(2025, 1, 1), end_exclusive=date(2026, 1, 1))


@pytest.fixture(scope="module")
def repo(snapshot):
    return PostgresAnalyticsRepository(create_engine(Settings().database_url))


def by_id(result):
    return {m.metric_id: m for m in result.metrics}


def test_lax_sna_january_matches_independent_measurement(repo, snapshot):
    r = compare_airports(repo, snapshot_id=snapshot, airport_codes=["LAX", "SNA"], start=date(2025, 1, 1),
                         end_exclusive=date(2025, 2, 1))
    m = by_id(r)
    expect = {"cancellations_LAX": (158, 15157), "cancellations_SNA": (60, 3478),
              "departure_delay_LAX": (2072, 14958), "departure_delay_SNA": (540, 3414)}
    for key, (num, den) in expect.items():
        assert (m[key].numerator, m[key].denominator) == (num, den), key
    assert round(m["arrival_delay_LAX"].value * 100, 2) == Decimal("15.40")
    assert round(m["arrival_delay_SNA"].value * 100, 2) == Decimal("15.11")
    assert round(m["delay_minutes_SNA"].value, 2) == Decimal("87.86")
    assert "passenger_cap_use_SNA" not in m  # one month cannot be compared with an annual cap


def test_full_year_comparison_estimates_cap_use(repo, snapshot):
    r = compare_airports(repo, snapshot_id=snapshot, airport_codes=["lax", "SNA"], **YEAR)
    cap = by_id(r)["passenger_cap_use_SNA"]
    assert cap.state == "estimated" and cap.denominator == 11_800_000
    assert any(s.title == "Legal and operating limits" for s in r.sections)


def test_comparison_input_errors(repo, snapshot):
    with pytest.raises(AnalysisError):
        compare_airports(repo, snapshot_id=snapshot, airport_codes=["LAX", "lax"], **YEAR)
    with pytest.raises(UnknownAirport):
        compare_airports(repo, snapshot_id=snapshot, airport_codes=["LAX", "XXX"], **YEAR)
    with pytest.raises(PeriodNotCovered):
        compare_airports(repo, snapshot_id=snapshot, airport_codes=["LAX", "SNA"], start=date(2024, 1, 1),
                         end_exclusive=date(2025, 1, 1))


def test_new_england_ranking(repo, snapshot):
    r = rank_airports(repo, snapshot_id=snapshot)
    assert r == rank_airports(repo, snapshot_id=snapshot)  # deterministic
    main = [row["airport"] for row in r.table.rows]
    reduced = [row["airport"] for row in r.sections[0].table.rows]
    unscored = {row["airport"]: row["reason"] for row in r.sections[1].table.rows}
    assert len(reduced) == 16 and len(main) == 10 and set(main) <= set(reduced)
    assert "HVN" in reduced and "HVN" not in main and unscored["HVN"] == "No delay records"
    assert "BDR" in unscored and "BDR" not in reduced  # 3 passengers: below the floor
    assert main[0] == "BGR"
    for row in r.table.rows:  # the shown points add up to the score
        assert abs(sum(v for k, v in row.items() if k.startswith("points_")) - row["score"]) < 0.25
    assert r.status == "partial" and [s.title for s in r.sections[2:]] == [
        "Project size that extra passenger fees could repay", "Expansion feasibility"]
    assert r.table.rows[0]["score"] == 61.5 and r.table.rows[0]["rank_range"] == "1"


@pytest.mark.parametrize("region,first,count", [("California", "SBP", 24), ("AK", "ANC", 22),
                                                ("United States", "BGR", 62)])
def test_other_regions_use_the_same_score(repo, snapshot, region, first, count):
    r = rank_airports(repo, snapshot_id=snapshot, region=region)
    assert r.table.rows[0]["airport"] == first and len(r.scope.airports) == count
    assert len(r.metrics) <= 36  # a wide ranking does not flood the key figures
    sizes = r.sections[2].table.rows
    assert [x["airport"] for x in sizes if x["cap"] == "Legal passenger cap"] == (["SNA"] if region != "AK" else [])
    assert ("not the whole United States" in r.summary) == (region == "United States")
    if region == "United States":
        assert "The largest amount was $526.2 million at Los Angeles International (LAX)" in r.summary
    assert any("not the whole United States" in x for x in r.limitations) == (region == "United States")


def test_project_size_matches_an_independent_sql_calculation(repo, snapshot, dsn):
    import psycopg

    rows = {x["airport"]: x["middle"] for x in rank_airports(repo, snapshot_id=snapshot).sections[2].table.rows}
    with psycopg.connect(dsn) as c:
        expected = dict(c.execute("""
            WITH t AS (SELECT airport_code a, fiscal_year y, value v FROM core.airport_forecast_annual
                       JOIN analytics.snapshot_ingest USING (ingest_id)
                       WHERE snapshot_id = %s AND metric = 'enplanements')
            SELECT t.a, round(sum(greatest(t.v - b.v, 0) * 4.5 / power(1.05::numeric, t.y - 2025)))::bigint
            FROM t JOIN t b ON b.a = t.a AND b.y = 2025 WHERE t.y BETWEEN 2026 AND 2045 GROUP BY 1""", (snapshot,)))
    assert all(abs(expected[a] - n) <= 1 for a, n in rows.items())


def test_sfo_demand(repo, snapshot):
    r = analyze_demand(repo, snapshot_id=snapshot, airport_code="SFO", **YEAR)
    m = by_id(r)
    assert (m["us_scheduled"].value, m["us_performed"].value, m["scheduled_shortfall"].value) == (167177, 166394, 783)
    assert m["latent_demand"].state == "missing" and m["latent_demand"].value is None
    assert any("Foreign airlines" in x and "20,951" in x for x in r.limitations)
    assert sum(row["shortfall"] for row in r.table.rows) == 783 and len(r.table.rows) == 12
    assert "cannot be estimated" in r.summary
