"""Prepare the database before serving requests; existing snapshots can start without source websites.

    python -m scripts.setup                  # migrate, ingest if missing, forecast if missing
    python -m scripts.setup --ingest         # reprocess cached/download missing artifacts
    python -m scripts.setup --refresh        # fetch fresh artifacts and republish as needed
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from airport_intel.application.forecast_view import MEASURE
from airport_intel.config import ROOT, Settings
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository
from scripts.forecast import code_version

SETUP_LOCK = 712002  # Session lock; ingestion takes its separate transaction lock (712001).


def stage(label: str, args: Sequence[str]) -> None:
    print(f"\n[setup] {label}", flush=True)
    subprocess.run([sys.executable, *args], cwd=ROOT, check=True)


def prepare(engine: Engine, *, year: int = 2025, ingest: bool = False, refresh: bool = False,
            skip_forecast: bool = False) -> None:
    # Serialise complete setup jobs, including migrations, across Compose invocations.
    # AUTOCOMMIT avoids holding an idle transaction throughout downloads and model fitting.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as lock:
        lock.execute(text("SELECT pg_advisory_lock(:key)"), {"key": SETUP_LOCK})
        try:
            stage("Applying database migrations", ["-m", "alembic", "upgrade", "head"])
            repo = PostgresAnalyticsRepository(engine)
            snapshot = repo.current_snapshot_id()
            if snapshot is None or ingest or refresh:
                args = ["-m", "scripts.ingest", "--year", str(year)]
                if refresh:
                    args.append("--refresh")
                stage("Loading data (download requests check source availability)", args)
                snapshot = repo.current_snapshot_id()
                if snapshot is None:
                    raise RuntimeError("Ingestion finished without publishing a current snapshot")
            else:
                print(f"[setup] Reusing snapshot {snapshot}; no source website check or download needed", flush=True)

            if not skip_forecast:
                version = code_version()
                existing = repo.latest_forecast(snapshot, "SFO", MEASURE)
                if existing and existing["code_version"] == version:
                    print("[setup] Reusing published SFO forecast for this snapshot and model code", flush=True)
                else:
                    stage("Backtesting and publishing the SFO passenger forecast", ["-m", "scripts.forecast"])
                    published = repo.latest_forecast(snapshot, "SFO", MEASURE)
                    if published is None or published["code_version"] != version:
                        raise RuntimeError("Forecasting finished without publishing a forecast for this model code")
            print("[setup] Complete; the database is ready for the local application", flush=True)
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": SETUP_LOCK})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--year", type=int, default=2025, help="traffic year to load when ingesting (default: 2025)")
    parser.add_argument("--ingest", action="store_true", help="run ingestion even if a snapshot exists; reuse cache")
    parser.add_argument("--refresh", action="store_true", help="run ingestion and download fresh source files")
    parser.add_argument("--skip-forecast", action="store_true", help="prepare statistics without a passenger forecast")
    args = parser.parse_args()
    engine = None
    try:
        engine = create_engine(Settings().database_url, pool_pre_ping=True)
        prepare(engine, year=args.year, ingest=args.ingest, refresh=args.refresh, skip_forecast=args.skip_forecast)
    except (subprocess.CalledProcessError, SQLAlchemyError, OSError, RuntimeError) as exc:
        print(f"[setup] Failed; database preparation is incomplete: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if engine is not None:
            engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
