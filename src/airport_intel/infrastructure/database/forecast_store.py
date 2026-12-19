"""Writes published forecasts to forecast.run/point/backtest. Needs the owner account (airport_reader can't write).

Publishing supersedes the earlier published run of the same snapshot, airport and measure in one transaction, so
the chat always reads exactly one published forecast.
"""
from __future__ import annotations

import json
import math
import uuid
from uuid import UUID

from sqlalchemy import Engine, text

from airport_intel.application.forecasting.publish import ForecastBundle

PUBLISH_LOCK = 712003

def _json(value) -> str:
    def clean(v):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items()}
        if isinstance(v, list | tuple):
            return [clean(x) for x in v]
        return v
    return json.dumps(clean(value), default=str)


class ForecastStore:
    def __init__(self, engine: Engine):
        self._engine = engine

    def publish(self, snapshot_id: UUID, bundle: ForecastBundle, code_version: str) -> UUID:
        """Stores the bundle; status 'published' when it has a champion, otherwise 'failed' (kept for audit)."""
        forecast_id = uuid.uuid4()
        status = "published" if bundle.champion_id else "failed"
        key = {"sid": snapshot_id, "code": bundle.airport_code, "measure": bundle.measure}
        with self._engine.begin() as c:
            if status == "published":
                # One publisher at a time, or two could each supersede the old run and both stay published.
                # Not 712001 (ingest) or 712002: scripts/setup.py holds that one while it runs the forecast.
                c.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": PUBLISH_LOCK})
                c.execute(text("""UPDATE forecast.run SET status = 'superseded'
                                  WHERE snapshot_id = :sid AND airport_code = :code AND measure = :measure
                                    AND status = 'published'"""), key)
            c.execute(text("""
                INSERT INTO forecast.run (forecast_id, snapshot_id, airport_code, measure, champion_model_id,
                    train_start, train_end, horizon, code_version, config, choice_reason, status)
                VALUES (:fid, :sid, :code, :measure, :champion, :train_start, :train_end, :horizon, :code_version,
                    CAST(:config AS jsonb), :reason, :status)"""),
                {**key, "fid": forecast_id, "champion": bundle.champion_id, "train_start": bundle.train_start,
                 "train_end": bundle.train_end, "horizon": bundle.horizon, "code_version": code_version,
                 "config": _json({**bundle.config, "warnings": bundle.warnings}), "reason": bundle.choice_reason,
                 "status": status})
            rows = [{"fid": forecast_id, "model": mid, "month": p.month, "value": p.value, "lower": p.lower,
                     "upper": p.upper} for mid, pts in bundle.points.items() for p in pts]
            if rows:
                c.execute(text("""INSERT INTO forecast.point (forecast_id, model_id, month, value, lower, upper)
                                  VALUES (:fid, :model, :month, :value, :lower, :upper)"""), rows)
            metrics = [{"fid": forecast_id, "model": mid, "metrics": _json(m)} for mid, m in bundle.backtest.items()]
            if metrics:
                c.execute(text("""INSERT INTO forecast.backtest (forecast_id, model_id, metrics)
                                  VALUES (:fid, :model, CAST(:metrics AS jsonb))"""), metrics)
        return forecast_id

    def delete(self, forecast_id: UUID) -> None:
        """Removes one run and its rows (tests and manual clean-up). If it was the published run, the newest
        run it superseded is published again."""
        with self._engine.begin() as c:
            gone = c.execute(text("""DELETE FROM forecast.run WHERE forecast_id = :fid
                                     RETURNING snapshot_id, airport_code, measure, status"""),
                             {"fid": forecast_id}).first()
            if gone is not None and gone.status == "published":
                c.execute(text("""
                    UPDATE forecast.run SET status = 'published' WHERE forecast_id = (
                      SELECT forecast_id FROM forecast.run
                      WHERE snapshot_id = :sid AND airport_code = :code AND measure = :measure
                        AND status = 'superseded'
                      ORDER BY created_at DESC LIMIT 1)"""),
                          {"sid": gone.snapshot_id, "code": gone.airport_code, "measure": gone.measure})
