"""SN: seasonal naive (design section 7.2). Forecast month = the same calendar month one year earlier.

Also holds the small month/horizon helpers shared by the SD and RCSN baselines.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import date

from airport_intel.application.forecasting.types import (
    MAX_HORIZON,
    Fitted,
    ForecastPoint,
    ModelRejected,
    Series,
)


def add_months(d: date, k: int) -> date:
    idx = d.year * 12 + (d.month - 1) + k
    return date(idx // 12, idx % 12 + 1, 1)


def check_horizon(horizon: int) -> None:
    if isinstance(horizon, bool) or not isinstance(horizon, int) or not 1 <= horizon <= MAX_HORIZON:
        raise ValueError(f"horizon must be an integer in 1..{MAX_HORIZON}, got {horizon!r}")


def require_history(model_id: str, train: Series, min_history: int) -> None:
    valid = sum(1 for v in train.values if v is not None)
    if len(train.months) < 12 or valid < min_history:
        raise ModelRejected(model_id, f"needs {min_history} non-missing months, has {valid} of {len(train.months)}")


def same_month_median(train: Series, end: int, month: int) -> float | None:
    """Median of non-missing values of calendar `month` among train positions [0, end); None when there are none."""
    vals = [v for m, v in zip(train.months[:end], train.values[:end], strict=True)
            if m.month == month and v is not None]
    return statistics.median(vals) if vals else None


@dataclass(frozen=True)
class StepState:
    """Per-step precomputed forecast (h = index + 1). `value` None means the step is rejected with `reason`."""

    values: tuple[float | None, ...]
    reasons: tuple[str, ...]


def points_from_steps(model_id: str, fitted: Fitted, steps: StepState, horizon: int) -> list[ForecastPoint]:
    check_horizon(horizon)
    out: list[ForecastPoint] = []
    for h in range(1, horizon + 1):
        v = steps.values[h - 1]
        if v is None:
            raise ModelRejected(model_id, f"h={h}: {steps.reasons[h - 1]}")
        if not math.isfinite(v) or v < 0:
            raise ModelRejected(model_id, f"h={h}: invalid output {v!r}")
        out.append(ForecastPoint(month=add_months(fitted.train_end, h), value=float(v)))
    return out


class SeasonalNaive:
    """Repeat the same calendar month of the last training year.

    If that month is missing, use the median of the same calendar month in earlier training years; with none,
    that step is rejected (never a fabricated 0).
    """

    id = "SN"
    min_history = 12

    def fit(self, train: Series) -> Fitted:
        require_history(self.id, train, self.min_history)
        n = len(train.months)
        warnings: list[str] = []
        values: list[float | None] = []
        reasons: list[str] = []
        for h in range(1, MAX_HORIZON + 1):
            pos = n - 12 + (h - 1)  # same calendar month one year before step h
            v = train.values[pos]
            month = train.months[pos]
            if v is None:
                v = same_month_median(train, pos, month.month)
                if v is None:
                    reasons.append(f"{month.isoformat()} missing and no earlier same-month value")
                else:
                    warnings.append(f"{month.isoformat()} missing; used earlier same-month median {v:.6g}")
                    reasons.append("")
            else:
                reasons.append("")
            values.append(v)
        return Fitted(self.id, train.months[-1], StepState(tuple(values), tuple(reasons)), warnings)

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        return points_from_steps(self.id, fitted, fitted.state, horizon)
