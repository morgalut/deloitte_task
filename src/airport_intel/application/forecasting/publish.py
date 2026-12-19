"""Build a publishable forecast (design 7.3/7.4): backtest, choose a champion, refit, forecast, add intervals.

Runs offline (scripts/forecast.py); the chat only reads the stored result. Pure application code: the caller
loads the series and stores the bundle.

- Backtest every candidate at each origin in `origin_range` (rolling window by default, as validated).
- Choose the champion with champion.choose_champion; every candidate's metrics are kept.
- Refit the champion and every other candidate on the latest training window (the same window length the
  backtest validated, ending at the last observed month) and forecast `horizon` months.
- Champion intervals: empirical 10th/90th percentiles of the champion's out-of-fold relative errors at each
  horizon, only with at least `min_interval_samples` errors at that horizon; otherwise None (not calibrated).
"""
from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .backtest import BacktestResult, Window, add_months, backtest, training_window
from .champion import ChampionDecision, ChampionPolicy, choose_champion
from .types import MAX_HORIZON, Forecaster, ForecastPoint, ModelRejected, Series

INTERVAL_COVERAGE = 0.8
MIN_INTERVAL_SAMPLES = 20


@dataclass
class ForecastBundle:
    airport_code: str
    measure: str
    champion_id: str | None
    status: str  # "selected", "baseline_fallback" or "no_forecast"
    choice_reason: str
    train_start: date
    train_end: date
    horizon: int
    points: dict[str, list[ForecastPoint]]  # model id -> forecast; intervals only on the champion
    backtest: dict[str, dict[str, Any]]  # model id -> metrics stored in forecast.backtest
    config: dict[str, Any]
    warnings: dict[str, list[str]] = field(default_factory=dict)
    result: BacktestResult | None = None
    decision: ChampionDecision | None = None


def _quantile_bounds(errors: list[float]) -> tuple[float, float]:
    deciles = statistics.quantiles(errors, n=10, method="inclusive")
    return deciles[0], deciles[-1]


def interval_errors(result: BacktestResult, model_id: str, horizon: int) -> dict[int, list[float]]:
    """Relative out-of-fold errors actual / forecast - 1 by horizon step (1-based); skips zero forecasts."""
    out: dict[int, list[float]] = {h: [] for h in range(1, horizon + 1)}
    for f in result.folds_for(model_id):
        if not f.evaluated:
            continue
        for h, (y, p) in enumerate(zip(f.actuals, f.predictions, strict=False), start=1):
            if h <= horizon and y is not None and p > 0:
                out[h].append(y / p - 1)
    return out


def _metrics(result: BacktestResult, decision: ChampionDecision, model_id: str) -> dict[str, Any]:
    s = result.summaries[model_id]
    c = next((c for c in decision.candidates if c.model_id == model_id), None)
    common = c is not None and c.full_wape is not None
    return {
        "wape_1": s.one_step_wape, "mae_1": s.one_step_mae, "bias_1": s.one_step_bias,
        "samples_1": s.one_step_samples,
        # 12-step pooled metrics on the windows common to all eligible models (what the champion rule
        # compared); for an ineligible model, on its own complete windows.
        "wape_12": c.full_wape if common else s.full_wape,
        "mae": c.full_mae if common else s.full_mae,
        "bias": c.full_bias if common else s.full_bias,
        "mase": c.full_mase if common else s.full_mase,
        "windows_12": c.common_windows if common else s.full_windows,
        "folds": s.folds_evaluated, "rejected": s.folds_rejected, "folds_total": s.folds_total,
        "eligible": bool(c and c.eligible), "ineligible_reason": c.ineligible_reason if c else None,
        "rejection_reasons": list(s.rejection_reasons[:3]),
    }


def _fit_predict(model: Forecaster, train: Series, horizon: int) -> tuple[list[ForecastPoint], list[str]]:
    observed = sum(v is not None for v in train.values)
    if observed < int(getattr(model, "min_history", 0) or 0):
        raise ModelRejected(model.id, f"needs {model.min_history} observed months, has {observed}")
    fitted = model.fit(train)
    points = model.predict(fitted, horizon)
    expected = [add_months(train.months[-1], k) for k in range(1, horizon + 1)]
    if [p.month for p in points] != expected:
        raise ModelRejected(model.id, "forecast months do not follow the training data")
    for p in points:
        if not (p.value == p.value and 0 <= p.value < float("inf")):
            raise ModelRejected(model.id, f"invalid value {p.value!r} for {p.month}")
    return points, list(fitted.warnings)


def build_forecast(series: Series, models: Sequence[Forecaster], origin_range: tuple[date, date],
                   horizon: int = MAX_HORIZON, *, window: Window = "rolling", train_months: int = 36,
                   policy: ChampionPolicy | None = None,
                   min_interval_samples: int = MIN_INTERVAL_SAMPLES) -> ForecastBundle:
    if not 1 <= horizon <= MAX_HORIZON:
        raise ValueError(f"horizon must be between 1 and {MAX_HORIZON}")
    if not series.months:
        raise ValueError("empty series")
    policy = policy or ChampionPolicy()
    first, last = origin_range
    result = backtest(series, models, first_origin=first, last_origin=last, horizon=horizon, window=window,
                      train_months=train_months)
    decision = choose_champion(result, policy)
    champion, status, reason = decision.champion_id, decision.status, decision.reason

    train = training_window(series, add_months(series.months[-1], 1), window, train_months)
    points: dict[str, list[ForecastPoint]] = {}
    warnings: dict[str, list[str]] = {}
    for model in models:
        try:
            points[model.id], warnings[model.id] = _fit_predict(model, train, horizon)
        except Exception as e:  # recorded, never replaced by zeros
            warnings[model.id] = [f"final fit rejected: {getattr(e, 'reason', None) or f'{type(e).__name__}: {e}'}"]
    if champion is not None and champion not in points:
        failed = champion
        champion = policy.baseline_id if policy.baseline_id in points else None
        status = "baseline_fallback" if champion else "no_forecast"
        reason += (f" {failed} could not be refitted on the latest data ({warnings[failed][0]}); "
                   + (f"the baseline {champion} is published instead." if champion else "no forecast is published."))

    intervals = "none"
    if champion is not None:
        errors = interval_errors(result, champion, horizon)
        calibrated = []
        for h, p in enumerate(points[champion], start=1):
            e = errors.get(h, [])
            if len(e) >= min_interval_samples:
                lo, hi = _quantile_bounds(e)
                calibrated.append(ForecastPoint(p.month, p.value, max(0.0, p.value * (1 + lo)),
                                                max(0.0, p.value * (1 + hi))))
            else:
                calibrated.append(p)
        points[champion] = calibrated
        intervals = f"{sum(p.lower is not None for p in calibrated)} of {horizon} months"

    config = {
        "window": window, "train_months": train_months if window == "rolling" else None, "horizon": horizon,
        "first_origin": str(result.origins[0]) if result.origins else str(first),
        "last_origin": str(result.origins[-1]) if result.origins else str(last),
        "origins": len(result.origins), "models": [m.id for m in models],
        "common_windows": len(decision.common_origins),
        "policy": (f"lowest 12-step pooled WAPE on common windows; simpler model within "
                   f"{policy.wape_tolerance_pp} pp WAPE and {policy.bias_tolerance_pp} pp bias preferred "
                   f"(order {' < '.join(policy.simplicity_order)}); eligible with >= "
                   f"{policy.min_fold_share:.0%} of folds evaluated"),
        "interval": {"coverage": INTERVAL_COVERAGE, "method": "empirical quantiles of out-of-fold relative "
                     "errors by horizon", "min_samples": min_interval_samples, "calibrated": intervals},
    }
    return ForecastBundle(
        airport_code=series.airport_code, measure=series.measure, champion_id=champion, status=status,
        choice_reason=reason, train_start=train.months[0], train_end=train.months[-1], horizon=horizon,
        points=points, backtest={mid: _metrics(result, decision, mid) for mid in result.summaries},
        config=config, warnings=warnings, result=result, decision=decision)
