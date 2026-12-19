"""STL_ETS candidate (design section 7.2): Huber calendar regression + robust STL + additive damped-trend ETS.

Pipeline, fitted on the training view only:
1. Huber regression (statsmodels RLM, HuberT) of the scaled series on the calendar features. A linear trend and
   low-order Fourier harmonics are included as nuisance controls so the calendar coefficients do not soak up trend
   or the fixed seasonal shape (only the calendar part is ever subtracted).
2. The calendar contribution, centred on its training mean, is subtracted.
3. Robust STL(period=12, seasonal=7) decomposes the calendar-adjusted series.
4. Additive damped-trend ETS (no seasonal term) is fitted to the deseasonalised signal.
Prediction adds back the seasonal value of the matching month of year (the last fitted cycle, indexed by month, so
any horizon 1..12 works) and the future calendar contribution, then undoes the scaling.

Raw input is never rewritten and nothing is masked automatically. Up to two missing training months are linearly
interpolated for the decomposition only (recorded as a warning); more missing months reject the model.
"""
from __future__ import annotations

import math
import warnings
from dataclasses import dataclass
from datetime import date

import numpy as np
import statsmodels.api as sm
from statsmodels.tools.sm_exceptions import ConvergenceWarning
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.seasonal import STL

from airport_intel.application.forecasting.calendar import FEATURE_NAMES, calendar_features
from airport_intel.application.forecasting.types import (
    MAX_HORIZON,
    Fitted,
    ForecastPoint,
    ModelRejected,
    Series,
)

PERIOD = 12
STL_SEASONAL = 7
FOURIER_ORDER = 3  # nuisance seasonal controls in the calendar regression only
MAX_INTERPOLATED = 2


def _add_months(d: date, k: int) -> date:
    idx = d.year * 12 + (d.month - 1) + k
    return date(idx // 12, idx % 12 + 1, 1)


@dataclass(frozen=True)
class _State:
    scale: float  # training median of observed values; all internal fitting is on y / scale
    cal_coef: np.ndarray  # coefficients of the kept calendar columns
    cal_cols: tuple[int, ...]  # indices into FEATURE_NAMES that were identifiable in training
    cal_mean: float  # training mean of the calendar contribution (scaled units)
    last_cycle: np.ndarray  # seasonal component of the last PERIOD training months
    last_cycle_start: date  # month of last_cycle[0]
    ets_forecast: np.ndarray  # MAX_HORIZON steps of the deseasonalised, calendar-adjusted level (scaled units)


def _fourier(t: np.ndarray, month_index: np.ndarray) -> np.ndarray:
    cols = []
    for k in range(1, FOURIER_ORDER + 1):
        ang = 2.0 * np.pi * k * month_index / PERIOD
        cols += [np.sin(ang), np.cos(ang)]
    return np.column_stack(cols) if cols else np.empty((len(t), 0))


class StlEts:
    id = "STL_ETS"
    min_history = 36

    def fit(self, train: Series) -> Fitted:
        notes: list[str] = []
        n = len(train.values)
        if n == 0:
            raise ModelRejected(self.id, "empty training series")
        # None is the only missing marker; a NaN/inf/negative that slipped past Series validation is corrupt input.
        present = [float(v) for v in train.values if v is not None]
        if any(not math.isfinite(v) or v < 0 for v in present):
            raise ModelRejected(self.id, "training values must be finite and non-negative (None marks missing)")
        raw = np.array([np.nan if v is None else float(v) for v in train.values], dtype=float)
        observed = np.isfinite(raw)
        n_obs = int(observed.sum())
        if n_obs < self.min_history:
            raise ModelRejected(self.id, f"needs {self.min_history} observed months, got {n_obs}")
        n_missing = n - n_obs
        if n_missing > MAX_INTERPOLATED:
            raise ModelRejected(self.id, f"{n_missing} missing months in training window (max {MAX_INTERPOLATED})")

        scale = float(np.median(raw[observed]))
        if not np.isfinite(scale) or scale <= 0:
            raise ModelRejected(self.id, "training median is zero; scale unusable")
        y = raw / scale

        months = list(train.months)
        t = np.arange(n, dtype=float)
        month_index = np.array([m.month - 1 for m in months], dtype=float)
        cal = calendar_features(months)

        # Calendar columns constant over training cannot be estimated; drop them rather than fit noise.
        cal_cols = tuple(j for j in range(cal.shape[1]) if np.ptp(cal[observed, j]) > 0)
        x = np.column_stack([np.ones(n), t / n, _fourier(t, month_index), cal[:, list(cal_cols)]])

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                rlm = sm.RLM(y[observed], x[observed], M=sm.robust.norms.HuberT()).fit()
            except (ValueError, np.linalg.LinAlgError) as exc:
                raise ModelRejected(self.id, f"calendar regression failed: {exc}") from exc
            self._check_warnings(caught, notes, "calendar regression")
        params = np.asarray(rlm.params, dtype=float)
        if not np.isfinite(params).all():
            raise ModelRejected(self.id, "calendar regression produced non-finite coefficients")
        cal_coef = params[x.shape[1] - len(cal_cols):]
        contrib = cal[:, list(cal_cols)] @ cal_coef
        cal_mean = float(contrib[observed].mean())
        adjusted = y - (contrib - cal_mean)

        if n_missing:
            missing_months = [months[i].isoformat() for i in np.flatnonzero(~observed)]
            adjusted = np.interp(t, t[observed], adjusted[observed])
            notes.append(f"interpolated {n_missing} missing month(s) for decomposition only: {missing_months}")

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            stl = STL(adjusted, period=PERIOD, seasonal=STL_SEASONAL, robust=True).fit()
            self._check_warnings(caught, notes, "STL")
            seasonal = np.asarray(stl.seasonal, dtype=float)
            deseason = adjusted - seasonal
            if not np.isfinite(deseason).all():
                raise ModelRejected(self.id, "STL produced non-finite components")
            try:
                ets = ExponentialSmoothing(
                    deseason, trend="add", damped_trend=True, seasonal=None, initialization_method="estimated"
                ).fit()
            except (ValueError, np.linalg.LinAlgError) as exc:
                raise ModelRejected(self.id, f"ETS fit failed: {exc}") from exc
            self._check_warnings(caught, notes, "ETS")
        retvals = getattr(ets, "mle_retvals", None)
        if retvals is not None and not bool(getattr(retvals, "success", True)):
            raise ModelRejected(self.id, f"ETS optimiser did not converge: {getattr(retvals, 'message', '')}")
        ets_forecast = np.asarray(ets.forecast(MAX_HORIZON), dtype=float)
        if not np.isfinite(ets_forecast).all():
            raise ModelRejected(self.id, "ETS forecast is non-finite")

        dropped = [FEATURE_NAMES[j] for j in range(cal.shape[1]) if j not in cal_cols]
        if dropped:
            notes.append(f"calendar features constant in training, not used: {dropped}")

        state = _State(
            scale=scale,
            cal_coef=cal_coef,
            cal_cols=cal_cols,
            cal_mean=cal_mean,
            last_cycle=seasonal[-PERIOD:].copy(),
            last_cycle_start=months[n - PERIOD],
            ets_forecast=ets_forecast,
        )
        return Fitted(model_id=self.id, train_end=months[-1], state=state, warnings=notes)

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        if not isinstance(horizon, int) or horizon < 1 or horizon > MAX_HORIZON:
            raise ValueError(f"horizon must be an integer in 1..{MAX_HORIZON}, got {horizon!r}")
        st: _State = fitted.state
        future = [_add_months(fitted.train_end, h) for h in range(1, horizon + 1)]
        start = st.last_cycle_start.year * 12 + st.last_cycle_start.month - 1
        seas = np.array([st.last_cycle[(m.year * 12 + m.month - 1 - start) % PERIOD] for m in future])
        cal = calendar_features(future)[:, list(st.cal_cols)]
        values = (st.ets_forecast[:horizon] + seas + (cal @ st.cal_coef - st.cal_mean)) * st.scale
        if not np.isfinite(values).all():
            raise ModelRejected(self.id, "forecast is non-finite")
        if (values < 0).any():
            raise ModelRejected(self.id, f"forecast is negative ({float(values.min()):.3g}); not clamped to 0")
        return [ForecastPoint(month=m, value=float(v)) for m, v in zip(future, values, strict=True)]

    def _check_warnings(self, caught: list[warnings.WarningMessage], notes: list[str], stage: str) -> None:
        for w in caught:
            msg = f"{stage}: {w.category.__name__}: {w.message}"
            if issubclass(w.category, ConvergenceWarning):
                raise ModelRejected(self.id, f"no convergence ({msg})")
            notes.append(msg)
