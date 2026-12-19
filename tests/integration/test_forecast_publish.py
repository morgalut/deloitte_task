"""Publishing a forecast (owner account) and reading it back (airport_reader), on a synthetic series.

The rows use a made-up airport code under the current snapshot, so the real SFO forecast is untouched; every
row created here is deleted again.
"""
import math
from datetime import date

import psycopg
import pytest
from sqlalchemy import create_engine

from airport_intel.application.forecast_view import MEASURE, forecast_view
from airport_intel.application.forecasting.models.seasonal_drift import SeasonalDrift
from airport_intel.application.forecasting.models.seasonal_naive import SeasonalNaive
from airport_intel.application.forecasting.publish import build_forecast
from airport_intel.application.forecasting.types import Series
from airport_intel.config import Settings
from airport_intel.infrastructure.database.forecast_store import ForecastStore
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository

pytestmark = pytest.mark.db
CODE = "ZZTEST"


def synthetic() -> Series:
    months = tuple(date(2020 + i // 12, i % 12 + 1, 1) for i in range(60))
    values = tuple(1_000_000 * (1 + 0.004 * i) * (1 + 0.2 * math.sin(2 * math.pi * i / 12)) for i in range(60))
    return Series(CODE, MEASURE, months, values)


@pytest.fixture(scope="module")
def engines(snapshot):
    s = Settings()
    owner, reader = create_engine(s.database_url), create_engine(s.database_readonly_url)
    yield owner, reader
    owner.dispose()
    reader.dispose()


def test_publish_and_read_back(engines, snapshot):
    owner, reader = engines
    store, repo = ForecastStore(owner), PostgresAnalyticsRepository(reader)
    bundle = build_forecast(synthetic(), [SeasonalNaive(), SeasonalDrift()], (date(2022, 1, 1), date(2024, 12, 1)),
                            min_interval_samples=10)
    assert bundle.champion_id in {"SN", "SD"} and bundle.status in {"selected", "baseline_fallback"}
    assert bundle.train_end == date(2024, 12, 1) and bundle.train_start == date(2022, 1, 1)
    assert set(bundle.backtest) == {"SN", "SD"}
    created = []
    try:
        created.append(store.publish(snapshot, bundle, "test"))
        created.append(store.publish(snapshot, bundle, "test"))  # supersedes the first
        fc = repo.latest_forecast(snapshot, CODE, MEASURE)
        assert fc is not None and fc["forecast_id"] == created[1] and fc["status"] == "published"
        points = fc["points"][bundle.champion_id]
        assert len(points) == 12 and points[0]["month"] == date(2025, 1, 1)
        # Empirical error quantiles: on this smooth trend a biased model's band may not contain its point.
        assert all(p["lower"] is not None and 0 <= p["lower"] <= p["upper"] for p in points)
        assert set(fc["backtest"]) == {"SN", "SD"} and "wape_12" in fc["backtest"]["SN"]
        assert fc["config"]["train_months"] == 36

        # airport_reader reads the forecast tables (migration 0005) but cannot change them.
        with psycopg.connect(Settings().database_readonly_url.replace("+psycopg", ""), autocommit=True) as c:
            for table in ("forecast.run", "forecast.point", "forecast.backtest"):
                c.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchall()
            c.execute("SET default_transaction_read_only = off")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute("DELETE FROM forecast.run WHERE false")

        store.delete(created.pop())  # the earlier run is published again
        fc = repo.latest_forecast(snapshot, CODE, MEASURE)
        assert fc is not None and fc["forecast_id"] == created[0]
    finally:
        for fid in created:
            store.delete(fid)
    assert repo.latest_forecast(snapshot, CODE, MEASURE) is None


def test_two_publishers_at_once_leave_one_published(engines, snapshot):
    from concurrent.futures import ThreadPoolExecutor

    store = ForecastStore(engines[0])
    bundle = build_forecast(synthetic(), [SeasonalNaive()], (date(2022, 1, 1), date(2024, 12, 1)))
    try:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: store.publish(snapshot, bundle, "test"), range(8)))
        with psycopg.connect(Settings().database_url.replace("+psycopg", "")) as c:
            published = c.execute("SELECT count(*) FROM forecast.run WHERE airport_code = %s AND status = 'published'",
                                  (CODE,)).fetchone()[0]
        assert published == 1
    finally:
        with psycopg.connect(Settings().database_url.replace("+psycopg", "")) as c:
            c.execute("DELETE FROM forecast.run WHERE airport_code = %s", (CODE,))


def test_monthly_passengers_and_sfo_view(engines, snapshot):
    repo = PostgresAnalyticsRepository(engines[1])
    rows = repo.monthly_passengers(snapshot, "SFO")
    if not rows:
        pytest.skip("no DataSF passenger data in the snapshot")
    months = [m for m, _ in rows]
    assert months == sorted(set(months)) and all(v >= 0 for _, v in rows)
    r = forecast_view(repo, snapshot, "SFO", 12)  # published by scripts/forecast.py, or a pointer to it
    assert r.tool == "forecast" and r.status in {"ok", "insufficient_data"}
    if r.status == "ok":
        assert len([row for row in r.table.rows if row["forecast"] is not None]) == 12
