"""RCSN: robust calendar-adjusted seasonal naive with shrunk, damped recent growth (design section 7.2).

Steps, all on the training series only:

1. Huber regression (statsmodels RLM, HuberT) of y / scale on intercept + linear trend + calendar regressors +
   Fourier monthly harmonics. The calendar regressors are deviations from their long-run mean for the same calendar
   month (fixed 1990-2049 reference, known in advance), so the calendar contribution carries no fixed seasonality
   and the seasonal level is not removed twice. Only the calendar contribution c_t is subtracted: x_t = y_t - c_t.
2. Up to k recent valid pairs (x_t, x_{t-12}) from the last `pair_window` training months:
   r = sum(x_t) / sum(x_{t-12}); r_shrunk = 1 + lambda * (clip(r, lo, hi) - 1);
   effect(h) = 1 + (r_shrunk - 1) * phi ** ((h - 1) / 12).
3. prediction(h) = x(same month last year) * effect(h) + c(future month).

Fallbacks (each recorded in Fitted.warnings):
- same month last year missing -> median of x for that calendar month over the previous `profile_years` training
  years; none -> that step is rejected (ModelRejected at predict, never a fabricated 0);
- denominator <= threshold (min_denominator_fraction * typical |x| * pairs) -> additive damped paired mean
  difference d = sum(x_t - x_{t-12}) / pairs (actual pair count), prediction x_prev + lambda * d * phi**((h-1)/12);
  the same additive form is used for a step whose adjusted prior level is <= 0 (ratio not meaningful);
- no valid pairs -> plain calendar-adjusted seasonal baseline (effect 1).
Negative final values are clamped to 0 with a warning; non-finite values reject the step. No automatic anomaly
masking: reported observations are kept (the design's best SFO result was RCSN without the automatic mask).
"""
from __future__ import annotations

import math
import statistics
import warnings as _warnings
from dataclasses import dataclass
from datetime import date

import numpy as np

from airport_intel.application.forecasting.calendar import FEATURE_NAMES, calendar_features
from airport_intel.application.forecasting.models.seasonal_naive import (
    StepState,
    add_months,
    points_from_steps,
    require_history,
)
from airport_intel.application.forecasting.types import (
    MAX_HORIZON,
    Fitted,
    ForecastPoint,
    ModelRejected,
    Series,
)

_REF_YEARS = range(1990, 2050)


def _reference_means() -> np.ndarray:
    """(12, 3) long-run mean of each calendar feature per calendar month; fixed, so it leaks nothing."""
    months = [date(y, m, 1) for y in _REF_YEARS for m in range(1, 13)]
    return calendar_features(months).reshape(len(_REF_YEARS), 12, len(FEATURE_NAMES)).mean(axis=0)


_REF_MEANS = _reference_means()


def calendar_deviations(months: list[date] | tuple[date, ...]) -> np.ndarray:
    feats = calendar_features(months)
    return feats - _REF_MEANS[[m.month - 1 for m in months]]


@dataclass(frozen=True)
class RCSNState:
    steps: StepState
    scale: float
    calendar_coef: dict[str, float]  # per kept calendar feature, in units of the original series
    mode: str  # "ratio" | "additive" | "seasonal"
    ratio_raw: float | None
    ratio_shrunk: float | None
    additive_diff: float | None
    pairs: int


class RCSN:
    id = "RCSN"
    min_history = 24

    def __init__(
        self,
        k: int = 3,
        clip_low: float = 0.75,
        clip_high: float = 1.35,
        shrink: float = 0.7,
        damping: float = 0.85,
        fourier_order: int = 3,
        use_calendar: bool = True,
        pair_window: int = 12,
        profile_years: int = 3,
        min_denominator_fraction: float = 0.1,
    ):
        if k < 1 or not 0 < clip_low <= 1 <= clip_high or not 0 <= shrink <= 1 or not 0 < damping <= 1:
            raise ValueError("invalid RCSN hyperparameters")
        if not 0 <= fourier_order <= 6 or pair_window < 1 or profile_years < 1:
            raise ValueError("invalid RCSN hyperparameters")
        self.k, self.clip_low, self.clip_high = k, clip_low, clip_high
        self.shrink, self.damping, self.fourier_order = shrink, damping, fourier_order
        self.use_calendar, self.pair_window, self.profile_years = use_calendar, pair_window, profile_years
        self.min_denominator_fraction = min_denominator_fraction

    # -- calendar regression -------------------------------------------------------------------------------------
    def _base_design(self, months: tuple[date, ...]) -> np.ndarray:
        n = len(months)
        t = (np.arange(n) - (n - 1) / 2) / 12.0
        cols = [np.ones(n), t]
        moy = np.array([m.month - 1 for m in months], dtype=float)
        for j in range(1, self.fourier_order + 1):
            cols.append(np.cos(2 * np.pi * j * moy / 12))
            if j < 6:  # sin at the Nyquist harmonic is identically zero
                cols.append(np.sin(2 * np.pi * j * moy / 12))
        return np.column_stack(cols)

    def _fit_calendar(
        self, train: Series, y: np.ndarray, valid: np.ndarray, scale: float, warnings: list[str]
    ) -> tuple[list[int], np.ndarray]:
        """Return kept calendar column indices and their coefficients in original units."""
        if not self.use_calendar:
            return [], np.zeros(0)
        from statsmodels.robust.norms import HuberT
        from statsmodels.robust.robust_linear_model import RLM

        base = self._base_design(train.months)[valid]
        cal = calendar_deviations(train.months)[valid]
        if np.linalg.matrix_rank(base) < base.shape[1]:
            raise ModelRejected(self.id, "trend/seasonal design is rank deficient")
        kept: list[int] = []
        design = base
        for j, name in enumerate(FEATURE_NAMES):
            trial = np.column_stack([design, cal[:, j]])
            if np.linalg.matrix_rank(trial) == trial.shape[1]:
                design, kept = trial, [*kept, j]
            else:
                warnings.append(f"calendar feature {name} not identifiable in training window; dropped")
        if design.shape[0] <= design.shape[1]:
            raise ModelRejected(self.id, "too few valid months for the calendar regression")
        if not kept:
            return [], np.zeros(0)
        try:
            with _warnings.catch_warnings(record=True) as caught:
                _warnings.simplefilter("always")
                res = RLM(y[valid] / scale, design, M=HuberT()).fit(maxiter=100)
        except Exception as exc:  # numerical failure of the robust fit
            raise ModelRejected(self.id, f"Huber regression failed: {exc}") from exc
        warnings.extend(f"huber: {w.message}" for w in caught)
        params = np.asarray(res.params, dtype=float)
        if not np.all(np.isfinite(params)):
            raise ModelRejected(self.id, "Huber regression produced non-finite coefficients")
        return kept, params[base.shape[1]:] * scale

    # -- fit / predict -------------------------------------------------------------------------------------------
    def fit(self, train: Series) -> Fitted:
        require_history(self.id, train, self.min_history)
        warnings: list[str] = []
        n = len(train.months)
        valid = np.array([v is not None for v in train.values])
        y = np.array([np.nan if v is None else float(v) for v in train.values])
        obs = y[valid]
        scale = float(np.median(obs))
        if scale <= 0:
            nonzero = obs[obs > 0]
            if nonzero.size == 0:
                raise ModelRejected(self.id, "all training values are zero")
            scale = float(nonzero.mean())
            warnings.append("training median is zero; scaled by nonzero mean")

        kept, coef = self._fit_calendar(train, y, valid, scale, warnings)
        future_months = tuple(add_months(train.months[-1], h) for h in range(1, MAX_HORIZON + 1))
        if kept:
            c_train = calendar_deviations(train.months)[:, kept] @ coef
            c_future = calendar_deviations(future_months)[:, kept] @ coef
        else:
            c_train, c_future = np.zeros(n), np.zeros(MAX_HORIZON)
        x = y - c_train  # NaN where missing

        # recent valid pairs
        pairs: list[int] = []
        for t in range(n - 1, max(n - self.pair_window, 12) - 1, -1):
            if valid[t] and valid[t - 12]:
                pairs.append(t)
                if len(pairs) == self.k:
                    break
        typical = float(np.median(np.abs(x[valid])))
        mode, r_raw, r_shrunk, add_d = "seasonal", None, None, None
        if not pairs:
            warnings.append("no valid recent year-over-year pairs; plain seasonal baseline")
        else:
            if len(pairs) < self.k:
                warnings.append(f"only {len(pairs)} of {self.k} recent pairs valid")
            num = float(sum(x[t] for t in pairs))
            den = float(sum(x[t - 12] for t in pairs))
            add_d = (num - den) / len(pairs)
            threshold = self.min_denominator_fraction * typical * len(pairs)
            if den <= 0 or den <= threshold:
                mode = "additive"
                warnings.append(f"ratio denominator {den:.6g} <= {threshold:.6g}; "
                                f"additive damped difference {add_d:.6g}")
            else:
                mode = "ratio"
                r_raw = num / den
                r_clip = min(max(r_raw, self.clip_low), self.clip_high)
                if r_clip != r_raw:
                    warnings.append(f"ratio {r_raw:.6g} clipped to {r_clip:.6g}")
                r_shrunk = 1 + self.shrink * (r_clip - 1)

        values: list[float | None] = []
        reasons: list[str] = []
        for h in range(1, MAX_HORIZON + 1):
            pos = n - 12 + (h - 1)
            damp = self.damping ** ((h - 1) / 12)
            if valid[pos]:
                x_prev = float(x[pos])
            else:
                month = train.months[pos].month
                hist = [float(x[p]) for p in range(pos - 12, max(pos - 12 * self.profile_years, 0) - 1, -12)
                        if p >= 0 and valid[p] and train.months[p].month == month]
                if not hist:
                    values.append(None)
                    reasons.append(f"{train.months[pos].isoformat()} missing and no recent same-month profile")
                    continue
                x_prev = statistics.median(hist)
                warnings.append(f"h={h}: prior-year month missing; used recent same-month median {x_prev:.6g}")
            if mode == "ratio" and x_prev > 0:
                adjusted = x_prev * (1 + (r_shrunk - 1) * damp)  # type: ignore[operator]
            elif mode != "seasonal" and add_d is not None:
                if mode == "ratio":
                    warnings.append(f"h={h}: adjusted prior level {x_prev:.6g} <= 0; additive growth used")
                adjusted = x_prev + self.shrink * add_d * damp
            else:
                adjusted = x_prev
            pred = adjusted + float(c_future[h - 1])
            if not math.isfinite(pred):
                values.append(None)
                reasons.append("non-finite prediction")
                continue
            if pred < 0:
                warnings.append(f"h={h}: negative prediction {pred:.6g} clamped to 0")
                pred = 0.0
            values.append(pred)
            reasons.append("")

        state = RCSNState(
            steps=StepState(tuple(values), tuple(reasons)),
            scale=scale,
            calendar_coef={FEATURE_NAMES[j]: float(c) for j, c in zip(kept, coef, strict=True)},
            mode=mode,
            ratio_raw=r_raw,
            ratio_shrunk=r_shrunk,
            additive_diff=add_d,
            pairs=len(pairs),
        )
        return Fitted(self.id, train.months[-1], state, warnings)

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        return points_from_steps(self.id, fitted, fitted.state.steps, horizon)
