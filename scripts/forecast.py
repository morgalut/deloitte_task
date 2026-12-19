"""Backtest the forecasting models on SFO enplaned passengers and publish the champion's forecast.

    uv run python scripts/forecast.py                  # SFO, origins Jan 2023 to the latest possible
    uv run python scripts/forecast.py --first-origin 2023-01 --dry-run

Writes forecast.run/point/backtest with the owner account (DATABASE_URL). The chat reads the published run; it
never fits a model itself.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import sys
import time
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine

from airport_intel.application.forecast_view import ACTIVITY, MEASURE
from airport_intel.application.forecasting.publish import build_forecast
from airport_intel.application.forecasting.types import Series
from airport_intel.config import Settings
from airport_intel.infrastructure.database.forecast_store import ForecastStore
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository

PACKAGE = "airport_intel.application.forecasting"
MODELS = [("SN", "models.seasonal_naive", "SeasonalNaive"), ("SD", "models.seasonal_drift", "SeasonalDrift"),
          ("RCSN", "models.rcsn", "RCSN"), ("STL_ETS", "models.stl_ets", "StlEts")]


def load_models() -> tuple[list, list[str]]:
    models, skipped = [], []
    for model_id, module, cls in MODELS:
        try:
            models.append(getattr(importlib.import_module(f"{PACKAGE}.{module}"), cls)())
        except (ModuleNotFoundError, AttributeError) as e:
            skipped.append(f"{model_id} ({e})")
    return models, skipped


def code_version() -> str:
    root = Path(importlib.import_module(PACKAGE).__file__).parent
    digest = hashlib.sha256()
    for f in sorted(root.rglob("*.py")):
        digest.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes())
    # The CLI selects candidates and training defaults too; changes here must invalidate stored forecasts.
    digest.update(b"scripts/forecast.py\0" + Path(__file__).read_bytes())
    return f"forecasting-{digest.hexdigest()[:12]}"


def to_series(code: str, rows: list[tuple[date, int]]) -> Series:
    """Regular month index from the first to the last month; a month absent from the data stays None."""
    by_month = dict(rows)
    first, last = rows[0][0], rows[-1][0]
    months = []
    m = first
    while m <= last:
        months.append(m)
        m = date(m.year + m.month // 12, m.month % 12 + 1, 1)
    return Series(code, MEASURE, tuple(months), tuple(by_month.get(m) for m in months))


def pct(x: float | None) -> str:
    return "    n/a" if x is None else f"{100 * x:6.2f}%"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--airport", default="SFO")
    p.add_argument("--first-origin", default="2023-01", help="YYYY-MM")
    p.add_argument("--train-months", type=int, default=36)
    p.add_argument("--dry-run", action="store_true", help="backtest and print, do not publish")
    a = p.parse_args()

    engine = create_engine(Settings().database_url, pool_pre_ping=True)
    repo = PostgresAnalyticsRepository(engine)
    snapshot_id = repo.current_snapshot_id()
    if snapshot_id is None:
        print("No current snapshot; run scripts/ingest.py first.", file=sys.stderr)
        return 1
    rows = repo.monthly_passengers(snapshot_id, a.airport, ACTIVITY)
    if len(rows) < 24:
        print(f"Only {len(rows)} months of {ACTIVITY} passengers for {a.airport}; nothing to forecast.",
              file=sys.stderr)
        return 1
    series = to_series(a.airport.upper(), rows)
    models, skipped = load_models()
    if skipped:
        print("Skipped models (module not available): " + "; ".join(skipped))
    if not models:
        print("No model is available.", file=sys.stderr)
        return 1
    first = date.fromisoformat(f"{a.first_origin}-01")
    last = series.months[-1]  # the latest origin that still has an actual to score (1-step)
    print(f"{a.airport} {ACTIVITY} passengers {series.months[0]:%Y-%m} to {last:%Y-%m} ({len(series.months)} "
          f"months), snapshot {snapshot_id}")
    started = time.monotonic()
    bundle = build_forecast(series, models, (first, last), 12, train_months=a.train_months)
    res = bundle.result
    print(f"Origins {res.origins[0]:%Y-%m} to {res.origins[-1]:%Y-%m} ({len(res.origins)}), rolling "
          f"{a.train_months}-month training window, {time.monotonic() - started:.1f} s\n")
    print(f"{'model':<8} {'1-step WAPE':>11} {'n':>4} {'12-step WAPE':>12} {'windows':>8} {'bias':>8} "
          f"{'MASE':>6} {'rejected':>8}")
    for mid, m in bundle.backtest.items():
        mase = "   n/a" if m["mase"] is None else f"{m['mase']:6.3f}"
        flag = " <- champion" if mid == bundle.champion_id else ""
        print(f"{mid:<8} {pct(m['wape_1']):>11} {m['samples_1']:>4} {pct(m['wape_12']):>12} "
              f"{m['windows_12']:>8} {pct(m['bias']):>8} {mase:>6} {m['rejected']:>8}{flag}")
    print(f"\nChampion: {bundle.champion_id} ({bundle.status})\nReason: {bundle.choice_reason}")
    print(f"Intervals: {bundle.config['interval']['calibrated']} calibrated "
          f"({bundle.config['interval']['coverage']:.0%}, >= {bundle.config['interval']['min_samples']} "
          "errors per horizon)")
    for mid, w in bundle.warnings.items():
        if w:
            print(f"Warnings {mid}: {'; '.join(w[:3])}")
    if bundle.champion_id:
        print(f"\nForecast {bundle.champion_id}, trained {bundle.train_start:%Y-%m} to {bundle.train_end:%Y-%m}:")
        sn = {pt.month: pt.value for pt in bundle.points.get("SN", [])}
        for pt in bundle.points[bundle.champion_id]:
            band = (f"  80% {pt.lower:>11,.0f} - {pt.upper:>11,.0f}" if pt.lower is not None else "")
            base = f"  SN {sn[pt.month]:>11,.0f}" if pt.month in sn else ""
            print(f"  {pt.month:%Y-%m} {pt.value:>11,.0f}{band}{base}")
    if a.dry_run:
        print("\nDry run: nothing published.")
        return 0
    fid = ForecastStore(engine).publish(snapshot_id, bundle, code_version())
    print(f"\nPublished forecast {fid} (status {'published' if bundle.champion_id else 'failed'}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
