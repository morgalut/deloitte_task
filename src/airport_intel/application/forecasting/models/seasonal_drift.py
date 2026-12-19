"""SD: seasonal profile x recent year-over-year growth, tapered (design section 7.2).

    g = sum(last 3 months) / sum(the same 3 months a year earlier) - 1
    factor(h) tapers linearly from 1 + g at h = 1 to 1 + 0.5 g at h = T  (T = 1 uses the full g)
    prediction(h) = same month last year * factor(h)

taper="horizon" (default, id "SD") reproduces the exploratory benchmark: T is the *requested* horizon, so the
h=3 value differs between a 3-month and a 12-month request. The design treats it as a benchmark, not production.
taper="fixed" (id "SD_FIXED") always tapers over T = MAX_HORIZON (12), so each step's value is independent of the
requested horizon; it is the production-preferred variant and must be evaluated separately.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Literal

from airport_intel.application.forecasting.models.seasonal_naive import (
    add_months,
    check_horizon,
    require_history,
)
from airport_intel.application.forecasting.types import (
    MAX_HORIZON,
    Fitted,
    ForecastPoint,
    ModelRejected,
    Series,
)


@dataclass(frozen=True)
class _SDState:
    growth: float
    base: tuple[float | None, ...]  # same month last year for h = 1..12


def taper_factor(growth: float, h: int, taper_len: int) -> float:
    """1 + g at h = 1 down to 1 + 0.5 g at h = taper_len, linear in between; taper_len = 1 gives 1 + g."""
    if taper_len <= 1:
        return 1.0 + growth
    frac = min(h - 1, taper_len - 1) / (taper_len - 1)
    return 1.0 + growth * (1.0 - 0.5 * frac)


class SeasonalDrift:
    id = "SD"  # "SD_FIXED" when taper="fixed" (set per instance)
    min_history = 15  # 3 recent months plus their matches a year earlier

    def __init__(
        self,
        taper: Literal["horizon", "fixed"] = "horizon",
        window: int = 3,
        min_denominator_fraction: float = 0.1,
    ):
        if taper not in ("horizon", "fixed"):
            raise ValueError("taper must be 'horizon' or 'fixed'")
        if not 1 <= window <= 12:
            raise ValueError("window must be in 1..12")
        self.taper = taper
        self.window = window
        self.min_denominator_fraction = min_denominator_fraction
        self.id = "SD" if taper == "horizon" else "SD_FIXED"
        self.min_history = 12 + window

    def fit(self, train: Series) -> Fitted:
        require_history(self.id, train, self.min_history)
        n, w = len(train.months), self.window
        if n < 12 + w:
            raise ModelRejected(self.id, f"needs {12 + w} months for the growth window, has {n}")
        recent = train.values[n - w:]
        prior = train.values[n - 12 - w:n - 12]
        if any(v is None for v in recent) or any(v is None for v in prior):
            raise ModelRejected(self.id, "a growth-window month or its year-earlier match is missing")
        num, den = float(sum(recent)), float(sum(prior))  # type: ignore[arg-type]
        typical = statistics.median(v for v in train.values if v is not None)
        threshold = self.min_denominator_fraction * typical * w
        if den <= 0 or den <= threshold:
            raise ModelRejected(self.id, f"growth denominator {den:.6g} too small (threshold {threshold:.6g})")
        growth = num / den - 1.0
        base = tuple(train.values[n - 12 + i] for i in range(MAX_HORIZON))
        return Fitted(self.id, train.months[-1], _SDState(growth, base), [f"growth g={growth:.6g}"])

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        check_horizon(horizon)
        state: _SDState = fitted.state
        taper_len = horizon if self.taper == "horizon" else MAX_HORIZON
        out: list[ForecastPoint] = []
        for h in range(1, horizon + 1):
            base = state.base[h - 1]
            if base is None:
                raise ModelRejected(self.id, f"h={h}: same month last year is missing")
            value = base * taper_factor(state.growth, h, taper_len)
            if not value >= 0 or value == float("inf"):
                raise ModelRejected(self.id, f"h={h}: invalid output {value!r}")
            out.append(ForecastPoint(month=add_months(fitted.train_end, h), value=float(value)))
        return out
