"""Rolling-origin backtest (design section 7.4).

For every origin (cutoff month) and every candidate model, the model is fitted from scratch on the training window
strictly before the origin and predicts `horizon` months starting at the origin. Anything a model learns
(normalisation, calendar coefficients, thresholds, outlier flags) is therefore learned inside the fold: the backtest
only hands it `Series.until(origin)` trimmed to the window, never later months.

h=1 results use every fold whose origin month has an actual. Full-window results use only folds where all `horizon`
actuals exist (with horizon 12, the 12-step pooled metrics). Overlapping windows are not independent observations.

A model that raises ModelRejected (or any other exception), takes longer than `max_fit_seconds` to fit, or returns
the wrong number of points, wrong months, or non-finite/negative values is recorded as rejected for that fold. A
rejection is never turned into a zero forecast.
"""
from __future__ import annotations

import math
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from . import metrics
from .types import MAX_HORIZON, Forecaster, ModelRejected, Series

Window = Literal["rolling", "expanding"]


def add_months(month: date, n: int) -> date:
    index = month.year * 12 + month.month - 1 + n
    return date(index // 12, index % 12 + 1, 1)


@dataclass(frozen=True)
class FoldResult:
    origin: date  # first forecast month; training ends the month before
    model_id: str
    horizon: int
    train_start: date | None
    train_end: date | None
    train_observed: int  # non-missing training months
    predictions: tuple[float, ...]  # empty when rejected
    actuals: tuple[float | None, ...]  # `horizon` values; None = missing or beyond the data
    fit_seconds: float
    warnings: tuple[str, ...] = ()
    rejection: str | None = None  # plain-English reason, None when the fold was evaluated
    mase: float | None = None  # full-window MASE scaled by this fold's training seasonal-naive error

    @property
    def evaluated(self) -> bool:
        return self.rejection is None

    @property
    def complete(self) -> bool:
        """All `horizon` actuals are available (a full window)."""
        return len(self.actuals) == self.horizon and all(a is not None for a in self.actuals)


@dataclass(frozen=True)
class ModelSummary:
    model_id: str
    folds_total: int
    folds_evaluated: int
    folds_rejected: int
    rejection_reasons: tuple[str, ...]  # distinct reasons, in first-seen order
    one_step_wape: float | None
    one_step_mae: float | None
    one_step_bias: float | None
    one_step_samples: int  # h=1 points with an actual
    full_wape: float | None  # pooled over complete windows (12-step pooled WAPE when horizon is 12)
    full_mae: float | None
    full_bias: float | None
    full_mase: float | None  # mean of per-fold MASE
    full_windows: int
    full_samples: int


@dataclass(frozen=True)
class BacktestResult:
    airport_code: str
    measure: str
    window: Window
    train_months: int | None  # None for expanding
    horizon: int
    origins: tuple[date, ...]
    folds: tuple[FoldResult, ...]
    summaries: dict[str, ModelSummary] = field(default_factory=dict)

    def folds_for(self, model_id: str) -> list[FoldResult]:
        return [f for f in self.folds if f.model_id == model_id]


def training_window(series: Series, origin: date, window: Window, train_months: int) -> Series:
    """Months strictly before `origin`; for "rolling" only the last `train_months` of them."""
    train = series.until(origin)
    if window == "rolling" and len(train.months) > train_months:
        k = len(train.months) - train_months
        train = Series(train.airport_code, train.measure, train.months[k:], train.values[k:])
    return train


def _origins(series: Series, first_origin: date, last_origin: date) -> tuple[date, ...]:
    if first_origin.day != 1 or last_origin.day != 1:
        raise ValueError("origins must be month starts")
    if first_origin > last_origin:
        raise ValueError("first_origin is after last_origin")
    # an origin needs at least one earlier month to train on and must be inside the data to be scored
    return tuple(m for m in series.months[1:] if first_origin <= m <= last_origin)


def _run_fold(
    model: Forecaster, train: Series, origin: date, horizon: int, actuals: tuple[float | None, ...],
    max_fit_seconds: float, clock: Callable[[], float],
) -> FoldResult:
    model_id = getattr(model, "id", type(model).__name__)
    observed = sum(v is not None for v in train.values)

    def result(rejection: str | None = None, predictions: tuple[float, ...] = (), seconds: float = 0.0,
               warnings: Sequence[str] = (), mase: float | None = None) -> FoldResult:
        return FoldResult(
            origin=origin, model_id=model_id, horizon=horizon,
            train_start=train.months[0] if train.months else None,
            train_end=train.months[-1] if train.months else None,
            train_observed=observed, predictions=predictions, actuals=actuals, fit_seconds=round(seconds, 6),
            warnings=tuple(warnings), rejection=rejection, mase=mase,
        )

    min_history = int(getattr(model, "min_history", 0) or 0)
    if observed < min_history:
        return result(f"insufficient history: {observed} observed training months, needs {min_history}")
    started = clock()
    try:
        fitted = model.fit(train)
    except ModelRejected as e:
        return result(f"fit rejected: {e.reason}", seconds=clock() - started)
    except Exception as e:  # a broken candidate must not stop the other candidates
        return result(f"fit failed: {type(e).__name__}: {e}", seconds=clock() - started)
    seconds = clock() - started
    warnings = list(getattr(fitted, "warnings", []) or [])
    if seconds > max_fit_seconds:
        return result(f"fit took {seconds:.1f} s, limit {max_fit_seconds:.0f} s", seconds=seconds, warnings=warnings)
    if fitted.train_end >= origin:
        return result(f"leakage: model reports training up to {fitted.train_end}, origin is {origin}",
                      seconds=seconds, warnings=warnings)
    try:
        points = model.predict(fitted, horizon)
    except ModelRejected as e:
        return result(f"predict rejected: {e.reason}", seconds=seconds, warnings=warnings)
    except Exception as e:  # recorded as a rejection, never a zero forecast
        return result(f"predict failed: {type(e).__name__}: {e}", seconds=seconds, warnings=warnings)
    expected = [add_months(origin, k) for k in range(horizon)]
    if len(points) != horizon:
        return result(f"returned {len(points)} points, expected {horizon}", seconds=seconds, warnings=warnings)
    if [p.month for p in points] != expected:
        return result("returned months do not follow the training cutoff", seconds=seconds, warnings=warnings)
    values: list[float] = []
    for p in points:
        v = p.value
        if not isinstance(v, int | float) or isinstance(v, bool) or not math.isfinite(v) or v < 0:
            return result(f"invalid prediction {v!r} for {p.month}", seconds=seconds, warnings=warnings)
        values.append(float(v))
    fold_mase = None
    if all(a is not None for a in actuals):
        fold_mase = metrics.mase(actuals, values, train.values)
    return result(None, tuple(values), seconds, warnings, fold_mase)


def summarise(model_id: str, folds: Sequence[FoldResult]) -> ModelSummary:
    evaluated = [f for f in folds if f.evaluated]
    reasons: list[str] = []
    for f in folds:
        if f.rejection is not None and f.rejection not in reasons:
            reasons.append(f.rejection)
    one_y = [f.actuals[0] for f in evaluated if f.actuals and f.actuals[0] is not None]
    one_p = [f.predictions[0] for f in evaluated if f.actuals and f.actuals[0] is not None]
    full = [f for f in evaluated if f.complete]
    full_y = [a for f in full for a in f.actuals]
    full_p = [p for f in full for p in f.predictions]
    mases = [f.mase for f in full if f.mase is not None]
    return ModelSummary(
        model_id=model_id,
        folds_total=len(folds),
        folds_evaluated=len(evaluated),
        folds_rejected=len(folds) - len(evaluated),
        rejection_reasons=tuple(reasons),
        one_step_wape=metrics.wape(one_y, one_p) if one_y else None,
        one_step_mae=metrics.mae(one_y, one_p) if one_y else None,
        one_step_bias=metrics.bias(one_y, one_p) if one_y else None,
        one_step_samples=len(one_y),
        full_wape=metrics.wape(full_y, full_p) if full_y else None,
        full_mae=metrics.mae(full_y, full_p) if full_y else None,
        full_bias=metrics.bias(full_y, full_p) if full_y else None,
        full_mase=statistics.fmean(mases) if mases else None,
        full_windows=len(full),
        full_samples=len(full_y),
    )


def backtest(
    series: Series,
    forecasters: Sequence[Forecaster],
    *,
    first_origin: date,
    last_origin: date,
    horizon: int = MAX_HORIZON,
    window: Window = "rolling",
    train_months: int = 36,
    max_fit_seconds: float = 10.0,
    clock: Callable[[], float] = time.perf_counter,
) -> BacktestResult:
    """Evaluate each forecaster at every origin in [first_origin, last_origin] that lies inside the series.

    Deterministic for deterministic models (fit_seconds aside). `max_fit_seconds` is checked after fit returns: a
    slower fit is rejected for that fold (it is not interrupted; models must bound their own work).
    """
    if not 1 <= horizon <= MAX_HORIZON:
        raise ValueError(f"horizon must be between 1 and {MAX_HORIZON}, got {horizon}")
    if window not in ("rolling", "expanding"):
        raise ValueError(f"window must be 'rolling' or 'expanding', got {window!r}")
    if window == "rolling" and train_months < 1:
        raise ValueError("train_months must be at least 1")
    ids = [getattr(m, "id", type(m).__name__) for m in forecasters]
    if len(set(ids)) != len(ids):
        raise ValueError(f"forecaster ids must be unique: {ids}")
    origins = _origins(series, first_origin, last_origin)
    by_month = dict(zip(series.months, series.values, strict=True))
    folds: list[FoldResult] = []
    for origin in origins:
        train = training_window(series, origin, window, train_months)
        actuals = tuple(by_month.get(add_months(origin, k)) for k in range(horizon))
        for model in forecasters:
            folds.append(_run_fold(model, train, origin, horizon, actuals, max_fit_seconds, clock))
    summaries = {mid: summarise(mid, [f for f in folds if f.model_id == mid]) for mid in ids}
    return BacktestResult(
        airport_code=series.airport_code, measure=series.measure, window=window,
        train_months=train_months if window == "rolling" else None, horizon=horizon,
        origins=origins, folds=tuple(folds), summaries=summaries,
    )
