"""Data profile of a monthly series before forecasting (design section 7.1).

The profile describes the series; it never changes it. Anomaly candidates are FLAGS for a person or a later
regime analysis to review. They are not masks: an earlier pipeline masked every month of 2023 at SFO because the
post-COVID recovery looked unusual, and that removed real, relevant observations from training.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date

from .types import Series

MAD_TO_SIGMA = 1.4826  # MAD of a normal distribution times this = standard deviation


@dataclass(frozen=True)
class AnomalyCandidate:
    month: date
    value: float
    expected: float  # median of the same calendar month over the whole history
    robust_z: float  # (residual - median residual) / (1.4826 * MAD of residuals)


@dataclass(frozen=True)
class SeriesProfile:
    airport_code: str
    measure: str
    first_month: date | None
    last_month: date | None
    history_length: int  # months in the index, observed or missing
    observed_months: int
    missing_count: int
    zero_count: int  # observed zeros (not missing)
    all_zero: bool  # every observed month is 0 (and at least one is observed)
    all_missing: bool  # nothing observed
    seasonality_strength: float | None  # 0..1, None when fewer than 24 observed months or no variation
    anomaly_candidates: tuple[AnomalyCandidate, ...] = field(default_factory=tuple)
    notes: tuple[str, ...] = field(default_factory=tuple)


def _centered_ma_2x12(values: tuple[float | None, ...]) -> list[float | None]:
    """Classic 2x12 centred moving average (trend estimate); None where any of the 13 values is missing."""
    out: list[float | None] = [None] * len(values)
    for i in range(6, len(values) - 6):
        window = values[i - 6 : i + 7]
        if any(v is None for v in window):
            continue
        w: list[float] = [float(v) for v in window]  # type: ignore[arg-type]
        out[i] = (0.5 * w[0] + sum(w[1:12]) + 0.5 * w[12]) / 12
    return out


def seasonality_strength(series: Series) -> float | None:
    """Strength of seasonality F_s = max(0, 1 - Var(R) / Var(S + R)) (Hyndman & Athanasopoulos, FPP3 4.3), using a
    simple classical decomposition instead of STL: detrend with the 2x12 centred moving average, take the mean
    detrended value of each calendar month as the seasonal component S, and the rest as remainder R. Near 1 means a
    strong, stable yearly pattern; near 0 means none. None with fewer than 24 observed months or no variation."""
    if sum(v is not None for v in series.values) < 24:
        return None
    trend = _centered_ma_2x12(series.values)
    detrended: list[tuple[int, float]] = [
        (m.month, float(v) - t)
        for m, v, t in zip(series.months, series.values, trend, strict=True)
        if v is not None and t is not None
    ]
    if len(detrended) < 12:
        return None
    by_month: dict[int, list[float]] = {}
    for month, d in detrended:
        by_month.setdefault(month, []).append(d)
    seasonal = {month: statistics.fmean(ds) for month, ds in by_month.items()}
    detrended_values = [d for _, d in detrended]
    remainder = [d - seasonal[month] for month, d in detrended]
    total_variance = statistics.pvariance(detrended_values)
    if total_variance == 0:
        return None
    return max(0.0, 1 - statistics.pvariance(remainder) / total_variance)


def anomaly_candidates(series: Series, *, threshold: float = 3.5) -> tuple[AnomalyCandidate, ...]:
    """Flag months far from their usual level for that calendar month.

    residual = value - median(all observed values of the same calendar month); robust z = (residual - median of
    residuals) / (1.4826 * MAD of residuals). |z| > `threshold` is flagged. Needs 2+ observations of a calendar month
    to compare; nothing is flagged when the MAD is 0. Flags only: callers must not drop or fill these months.
    """
    by_month: dict[int, list[float]] = {}
    for m, v in zip(series.months, series.values, strict=True):
        if v is not None:
            by_month.setdefault(m.month, []).append(float(v))
    medians = {month: statistics.median(vs) for month, vs in by_month.items() if len(vs) >= 2}
    residuals = [
        (m, float(v), medians[m.month], float(v) - medians[m.month])
        for m, v in zip(series.months, series.values, strict=True)
        if v is not None and m.month in medians
    ]
    if len(residuals) < 3:
        return ()
    centre = statistics.median(r for *_, r in residuals)
    mad = statistics.median(abs(r - centre) for *_, r in residuals)
    if mad == 0:
        return ()
    flagged = []
    for m, v, expected, r in residuals:
        z = (r - centre) / (MAD_TO_SIGMA * mad)
        if abs(z) > threshold:
            flagged.append(AnomalyCandidate(m, v, expected, round(z, 3)))
    return tuple(flagged)


def profile(series: Series, *, anomaly_threshold: float = 3.5) -> SeriesProfile:
    observed = [v for v in series.values if v is not None]
    zeros = sum(1 for v in observed if v == 0)
    all_missing = not observed
    all_zero = bool(observed) and zeros == len(observed)
    notes: list[str] = []
    if all_missing:
        notes.append("no observed months: insufficient data, no forecast")
    elif all_zero:
        notes.append("every observed month is zero: zero baseline only, no model fitting")
    if len(observed) < 24:
        notes.append("fewer than 24 observed months: seasonal models cannot be evaluated on full 12-month windows")
    candidates = () if all_missing or all_zero else anomaly_candidates(series, threshold=anomaly_threshold)
    if candidates:
        notes.append(f"{len(candidates)} anomaly candidate(s) flagged for review; observations kept unchanged")
    return SeriesProfile(
        airport_code=series.airport_code,
        measure=series.measure,
        first_month=series.months[0] if series.months else None,
        last_month=series.months[-1] if series.months else None,
        history_length=len(series.months),
        observed_months=len(observed),
        missing_count=len(series.values) - len(observed),
        zero_count=zeros,
        all_zero=all_zero,
        all_missing=all_missing,
        seasonality_strength=None if all_missing or all_zero else seasonality_strength(series),
        anomaly_candidates=candidates,
        notes=tuple(notes),
    )
