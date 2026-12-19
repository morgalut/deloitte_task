from __future__ import annotations

import math
import time
import warnings
from datetime import date

import numpy as np
import pytest

from airport_intel.application.forecasting.calendar import calendar_features
from airport_intel.application.forecasting.models.stl_ets import StlEts
from airport_intel.application.forecasting.types import MAX_HORIZON, ModelRejected, Series


def _months(start: date, n: int) -> tuple[date, ...]:
    base = start.year * 12 + start.month - 1
    return tuple(date((base + i) // 12, (base + i) % 12 + 1, 1) for i in range(n))


def _synthetic(n: int = 72, seed: int = 7) -> Series:
    """Seasonal shape + damped trend + calendar effect + noise, fixed seed."""
    rng = np.random.default_rng(seed)
    months = _months(date(2018, 1, 1), n)
    t = np.arange(n)
    level = 1_000_000 * (1 + 0.25 * (1 - 0.97**t))  # damped growth
    seasonal = 1 + 0.12 * np.sin(2 * np.pi * (t % 12) / 12) + 0.05 * np.cos(4 * np.pi * (t % 12) / 12)
    cal = calendar_features(months)
    calendar = 12_000 * (cal[:, 0] - 30.4) + 8_000 * (cal[:, 1] - 8.7) + 30_000 * cal[:, 2]
    noise = rng.normal(0, 8_000, n)
    y = level * seasonal + calendar + noise
    return Series("SYN", "enplaned_passengers", months, tuple(float(v) for v in y))


def _wape(actual: list[float], pred: list[float]) -> float:
    a, p = np.asarray(actual), np.asarray(pred)
    return float(np.abs(a - p).sum() / np.abs(a).sum())


def test_twelve_step_wape_on_synthetic_series() -> None:
    full = _synthetic(72)
    cutoff = full.months[60]
    model = StlEts()
    fitted = model.fit(full.until(cutoff))
    points = model.predict(fitted, 12)
    assert [p.month for p in points] == list(full.months[60:72])
    wape = _wape([float(v) for v in full.values[60:72]], [p.value for p in points])
    assert wape < 0.08, wape


@pytest.mark.parametrize("horizon", [1, MAX_HORIZON])
def test_horizon_1_and_12_finite_non_negative(horizon: int) -> None:
    series = _synthetic(60)
    model = StlEts()
    points = model.predict(model.fit(series), horizon)
    assert len(points) == horizon
    assert points[0].month == date(2023, 1, 1)
    assert all(math.isfinite(p.value) and p.value >= 0 for p in points)
    assert all(p.lower is None and p.upper is None for p in points)


@pytest.mark.parametrize("horizon", [0, MAX_HORIZON + 1, 24])
def test_horizon_out_of_range_raises_value_error(horizon: int) -> None:
    model = StlEts()
    fitted = model.fit(_synthetic(60))
    with pytest.raises(ValueError):
        model.predict(fitted, horizon)


def test_short_series_rejected() -> None:
    with pytest.raises(ModelRejected) as exc:
        StlEts().fit(_synthetic(30))
    assert exc.value.model_id == "STL_ETS"


def test_non_finite_value_inside_rejected() -> None:
    series = _synthetic(60)
    values = list(series.values)
    values[30] = float("nan")
    object.__setattr__(series, "values", tuple(values))  # bypass Series validation to simulate a corrupted input
    with pytest.raises(ModelRejected):
        StlEts().fit(series)


def test_too_many_missing_months_rejected() -> None:
    series = _synthetic(60)
    values = list(series.values)
    for i in (10, 20, 30):
        values[i] = None
    with pytest.raises(ModelRejected):
        StlEts().fit(Series(series.airport_code, series.measure, series.months, tuple(values)))


def test_few_missing_months_interpolated_with_warning_and_input_untouched() -> None:
    series = _synthetic(60)
    values = list(series.values)
    values[25] = None
    values[40] = None
    holed = Series(series.airport_code, series.measure, series.months, tuple(values))
    model = StlEts()
    fitted = model.fit(holed)
    assert any("interpolated 2 missing" in w for w in fitted.warnings)
    assert holed.values[25] is None and holed.values[40] is None
    points = model.predict(fitted, 12)
    assert all(math.isfinite(p.value) and p.value >= 0 for p in points)


def test_no_leakage_fit_identical_with_or_without_later_data() -> None:
    long = _synthetic(72)
    short = Series(long.airport_code, long.measure, long.months[:60], long.values[:60])
    cutoff = date(2023, 1, 1)
    model = StlEts()
    a = model.predict(model.fit(long.until(cutoff)), 12)
    b = model.predict(model.fit(short.until(cutoff)), 12)
    assert [p.value for p in a] == [p.value for p in b]


def test_deterministic_and_fast() -> None:
    series = _synthetic(60)
    model = StlEts()
    start = time.perf_counter()
    first = model.predict(model.fit(series), 12)
    elapsed = time.perf_counter() - start
    second = model.predict(model.fit(series), 12)
    assert [p.value for p in first] == [p.value for p in second]
    assert elapsed < 2.0, elapsed


def test_convergence_warning_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    from statsmodels.tools.sm_exceptions import ConvergenceWarning

    from airport_intel.application.forecasting.models import stl_ets

    real = stl_ets.ExponentialSmoothing

    class _Warns(real):  # type: ignore[misc, valid-type]
        def fit(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            warnings.warn("did not converge", ConvergenceWarning, stacklevel=2)
            return super().fit(*args, **kwargs)

    monkeypatch.setattr(stl_ets, "ExponentialSmoothing", _Warns)
    with pytest.raises(ModelRejected, match="no convergence"):
        StlEts().fit(_synthetic(60))


def test_all_zero_series_rejected_not_zero_forecast() -> None:
    months = _months(date(2018, 1, 1), 48)
    with pytest.raises(ModelRejected):
        StlEts().fit(Series("ZER", "enplaned_passengers", months, tuple(0.0 for _ in months)))


# ---- MEDIAN ensemble (optional P1 candidate) -------------------------------------------------------------------


class _Const:
    """Stub member: constant forecast, or rejection at fit/predict."""

    def __init__(self, id_: str, value: float, *, reject_fit: bool = False, reject_predict: bool = False):
        self.id, self.min_history, self.value = id_, 12, value
        self.reject_fit, self.reject_predict = reject_fit, reject_predict

    def fit(self, train: Series):  # type: ignore[no-untyped-def]
        from airport_intel.application.forecasting.types import Fitted

        if self.reject_fit:
            raise ModelRejected(self.id, "stub fit rejection")
        return Fitted(self.id, train.months[-1])

    def predict(self, fitted, horizon: int):  # type: ignore[no-untyped-def]
        from airport_intel.application.forecasting.types import ForecastPoint

        if self.reject_predict:
            raise ModelRejected(self.id, "stub predict rejection")
        base = fitted.train_end.year * 12 + fitted.train_end.month - 1
        return [
            ForecastPoint(date((base + h) // 12, (base + h) % 12 + 1, 1), self.value) for h in range(1, horizon + 1)
        ]


def test_median_of_valid_members() -> None:
    from airport_intel.application.forecasting.models.median import MedianEnsemble

    ens = MedianEnsemble([_Const("A", 1.0), _Const("B", 5.0), _Const("C", 2.0), _Const("D", 9.0, reject_predict=True)])
    fitted = ens.fit(_synthetic(60))
    points = ens.predict(fitted, 12)
    assert [p.value for p in points] == [2.0] * 12
    assert points[0].month == date(2023, 1, 1)
    assert any("D rejected at predict" in w for w in fitted.warnings)
    with pytest.raises(ValueError):
        ens.predict(fitted, 13)


def test_median_needs_two_valid_members() -> None:
    from airport_intel.application.forecasting.models.median import MedianEnsemble

    with pytest.raises(ModelRejected):
        MedianEnsemble([_Const("A", 1.0), _Const("B", 2.0, reject_fit=True)]).fit(_synthetic(60))
    ens = MedianEnsemble([_Const("A", 1.0), _Const("B", 2.0, reject_predict=True)])
    with pytest.raises(ModelRejected):
        ens.predict(ens.fit(_synthetic(60)), 3)


def test_median_with_stl_ets_member() -> None:
    from airport_intel.application.forecasting.models.median import MedianEnsemble

    series = _synthetic(60)
    ens = MedianEnsemble([StlEts(), _Const("A", 1_000_000.0)])
    points = ens.predict(ens.fit(series), 12)
    assert all(math.isfinite(p.value) and p.value > 0 for p in points)
