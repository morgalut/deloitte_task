"""Shared forecasting contract (design section 7.3). Every model, the backtest and the publisher use only this.

A series is a regular month-start index of complete observed months. `None` marks a missing month; 0 is an
observed zero. Models never see months after the training cutoff.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol

MAX_HORIZON = 12  # longer horizons are refused; strategic planning uses the FAA forecast instead


@dataclass(frozen=True)
class Series:
    airport_code: str
    measure: str  # e.g. "enplaned_passengers"
    months: tuple[date, ...]  # consecutive month starts, oldest first
    values: tuple[float | None, ...]  # same length; None = missing, never filled with 0

    def __post_init__(self) -> None:
        if len(self.months) != len(self.values):
            raise ValueError("months and values differ in length")
        for a, b in zip(self.months, self.months[1:], strict=False):
            if (b.year * 12 + b.month) - (a.year * 12 + a.month) != 1 or b.day != 1 or a.day != 1:
                raise ValueError("months must be consecutive month starts")
        for v in self.values:
            if v is not None and (v != v or v < 0 or v == float("inf")):
                raise ValueError("values must be finite and non-negative")

    def until(self, cutoff: date) -> Series:
        """The training view: only months strictly before `cutoff`."""
        n = sum(1 for m in self.months if m < cutoff)
        return Series(self.airport_code, self.measure, self.months[:n], self.values[:n])


@dataclass(frozen=True)
class ForecastPoint:
    month: date
    value: float  # finite, non-negative
    lower: float | None = None  # interval bounds only when calibrated; otherwise None
    upper: float | None = None


@dataclass
class Fitted:
    """What fit() returns. `state` is model-specific; `warnings` are kept for the published record."""

    model_id: str
    train_end: date  # last training month
    state: Any = None
    warnings: list[str] = field(default_factory=list)


class ModelRejected(Exception):
    """The model cannot produce a valid forecast for this series (too short, no convergence, non-finite).

    Callers fall back to an eligible baseline; a rejected model never yields a fabricated 0.
    """

    def __init__(self, model_id: str, reason: str):
        super().__init__(f"{model_id}: {reason}")
        self.model_id, self.reason = model_id, reason


class Forecaster(Protocol):
    id: str  # "SN", "SD", "RCSN", "STL_ETS", ...
    min_history: int  # months of non-missing history needed to fit

    def fit(self, train: Series) -> Fitted: ...

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        """`horizon` months after fitted.train_end, 1 <= horizon <= MAX_HORIZON; raises ModelRejected."""
        ...
