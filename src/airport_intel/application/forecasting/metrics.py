"""Forecast accuracy metrics (design section 7.4). Pure functions over sequences.

Every metric takes `actuals` and `predictions` of equal length and skips pairs whose actual is None (a missing month
is not an observed zero). A metric that cannot be computed returns None instead of a misleading number:
WAPE and bias when the sum of actuals is 0, MASE/RMSSE when the seasonal-naive training scale is 0 or the training
data has no lag-12 pair, and every metric when no pair is left.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

SEASON = 12


def _pairs(actuals: Sequence[float | None], predictions: Sequence[float]) -> list[tuple[float, float]]:
    if len(actuals) != len(predictions):
        raise ValueError("actuals and predictions differ in length")
    return [(float(y), float(p)) for y, p in zip(actuals, predictions, strict=True) if y is not None]


def wape(actuals: Sequence[float | None], predictions: Sequence[float]) -> float | None:
    """sum|y - yhat| / sum|y|, as a fraction (0.05 = 5%)."""
    pairs = _pairs(actuals, predictions)
    denominator = sum(abs(y) for y, _ in pairs)
    if not pairs or denominator == 0:
        return None
    return sum(abs(y - p) for y, p in pairs) / denominator


def mae(actuals: Sequence[float | None], predictions: Sequence[float]) -> float | None:
    """mean |y - yhat| in the series' units."""
    pairs = _pairs(actuals, predictions)
    if not pairs:
        return None
    return sum(abs(y - p) for y, p in pairs) / len(pairs)


def bias(actuals: Sequence[float | None], predictions: Sequence[float]) -> float | None:
    """sum(yhat - y) / sum(y), as a signed fraction: positive = over-forecast."""
    pairs = _pairs(actuals, predictions)
    denominator = sum(y for y, _ in pairs)
    if not pairs or denominator == 0:
        return None
    return sum(p - y for y, p in pairs) / denominator


def seasonal_naive_scale(train: Sequence[float | None], *, squared: bool = False, season: int = SEASON) -> float | None:
    """In-sample error of the lag-`season` naive forecast on the training data: mean |y_t - y_{t-12}|
    (mean squared difference when `squared`). Pairs with a missing side are skipped. None when no pair exists or
    the scale is 0 (a perfectly repeating or all-zero history cannot scale errors)."""
    diffs = [
        float(train[i]) - float(train[i - season])  # type: ignore[arg-type]
        for i in range(season, len(train))
        if train[i] is not None and train[i - season] is not None
    ]
    if not diffs:
        return None
    scale = sum(d * d for d in diffs) / len(diffs) if squared else sum(abs(d) for d in diffs) / len(diffs)
    return scale if scale > 0 else None


def mase(actuals: Sequence[float | None], predictions: Sequence[float], train: Sequence[float | None]) -> float | None:
    """MAE divided by the seasonal-naive (lag 12) MAE of the training data."""
    error, scale = mae(actuals, predictions), seasonal_naive_scale(train)
    return None if error is None or scale is None else error / scale


def rmsse(actuals: Sequence[float | None], predictions: Sequence[float], train: Sequence[float | None]) -> float | None:
    """sqrt(MSE / seasonal-naive (lag 12) mean squared difference of the training data)."""
    pairs = _pairs(actuals, predictions)
    scale = seasonal_naive_scale(train, squared=True)
    if not pairs or scale is None:
        return None
    return math.sqrt(sum((y - p) ** 2 for y, p in pairs) / len(pairs) / scale)
