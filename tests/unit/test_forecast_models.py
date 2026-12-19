"""Baseline forecasters SN, SD, RCSN and the calendar features (design sections 7.2, 16.3)."""
from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest

from airport_intel.application.forecasting.calendar import FEATURE_NAMES, calendar_features, easter_sunday
from airport_intel.application.forecasting.models.rcsn import RCSN
from airport_intel.application.forecasting.models.seasonal_drift import SeasonalDrift, taper_factor
from airport_intel.application.forecasting.models.seasonal_naive import SeasonalNaive, add_months
from airport_intel.application.forecasting.types import ModelRejected, Series

SEASON = np.array([0.80, 0.78, 0.92, 0.97, 1.02, 1.12, 1.20, 1.18, 1.03, 1.00, 0.95, 1.03])


def make_series(n: int = 60, start: date = date(2019, 1, 1), growth: float = 0.0, noise: float = 0.02,
                seed: int = 7) -> Series:
    rng = np.random.default_rng(seed)
    months = tuple(add_months(start, i) for i in range(n))
    vals = []
    for i, m in enumerate(months):
        level = 2_000_000 * (1 + growth) ** (i / 12)
        vals.append(float(level * SEASON[m.month - 1] * (1 + noise * rng.standard_normal())))
    return Series("SFO", "enplaned_passengers", months, tuple(vals))


def with_missing(s: Series, *idx: int) -> Series:
    vals = list(s.values)
    for i in idx:
        vals[i] = None
    return Series(s.airport_code, s.measure, s.months, tuple(vals))


ALL_MODELS = [SeasonalNaive(), SeasonalDrift(), SeasonalDrift(taper="fixed"), RCSN()]


# -- calendar --------------------------------------------------------------------------------------------------------

def test_easter_dates() -> None:
    assert easter_sunday(2024) == date(2024, 3, 31)
    assert easter_sunday(2025) == date(2025, 4, 20)
    assert easter_sunday(2026) == date(2026, 4, 5)
    assert easter_sunday(2019) == date(2019, 4, 21)
    assert easter_sunday(2008) == date(2008, 3, 23)


def test_calendar_features() -> None:
    assert FEATURE_NAMES == ("days_in_month", "weekend_days", "easter")
    f = calendar_features([date(2026, 2, 1), date(2024, 2, 1), date(2024, 3, 1), date(2025, 4, 1), date(2026, 3, 1)])
    assert f.shape == (5, 3)
    assert f[0].tolist() == [28, 8, 0]  # Feb 2026: starts Sunday, exactly 4 weeks
    assert f[1].tolist() == [29, 8, 0]  # Feb 2024 leap: Thu 1st .. Thu 29th
    assert f[2].tolist() == [31, 10, 1]  # Mar 2024: Fri 1st, Easter Mar 31
    assert f[3].tolist() == [30, 8, 1]
    assert f[4].tolist() == [31, 9, 0]
    assert calendar_features([]).shape == (0, 3)


# -- SN --------------------------------------------------------------------------------------------------------------

def test_sn_reproduces_last_year() -> None:
    s = make_series(36)
    model = SeasonalNaive()
    pts = model.predict(model.fit(s), 12)
    assert [p.month for p in pts] == [add_months(s.months[-1], h) for h in range(1, 13)]
    assert [p.value for p in pts] == list(s.values[-12:])
    assert all(p.lower is None and p.upper is None for p in pts)
    assert len(model.predict(model.fit(s), 5)) == 5


def test_sn_missing_month_uses_earlier_median_or_rejects() -> None:
    s = make_series(36)
    model = SeasonalNaive()
    gap = with_missing(s, 27)  # same calendar month at 3 and 15
    fitted = model.fit(gap)
    pts = model.predict(fitted, 12)
    assert pts[3].value == pytest.approx(np.median([s.values[3], s.values[15]]))
    assert fitted.warnings

    hole = with_missing(s, 3, 15, 27)
    fitted = model.fit(hole)
    assert len(model.predict(fitted, 3)) == 3  # steps before the hole are still fine
    with pytest.raises(ModelRejected):
        model.predict(fitted, 4)


# -- SD --------------------------------------------------------------------------------------------------------------

def _sd_series() -> Series:
    months = tuple(add_months(date(2023, 1, 1), i) for i in range(24))
    vals = [100.0 + i for i in range(12)] + [110.0 + i for i in range(12)]
    return Series("SFO", "enplaned_passengers", months, tuple(vals))


def test_sd_taper_hand_computed() -> None:
    s = _sd_series()
    # g = (119+120+121) / (109+110+111) - 1 = 360/330 - 1 = 1/11
    g = 1 / 11
    model = SeasonalDrift()
    fitted = model.fit(s)
    [p1] = model.predict(fitted, 1)
    assert p1.value == pytest.approx(110.0 * (1 + g))
    pts = model.predict(fitted, 12)
    assert pts[0].value == pytest.approx(110.0 * (1 + g))
    assert pts[11].value == pytest.approx(121.0 * (1 + 0.5 * g))
    assert pts[5].value == pytest.approx(115.0 * (1 + g * (1 - 0.5 * 5 / 11)))
    # horizon-dependent taper: h=3 differs between H=3 and H=12 requests
    assert model.predict(fitted, 3)[2].value == pytest.approx(112.0 * (1 + 0.5 * g))
    assert taper_factor(0.2, 1, 1) == pytest.approx(1.2)
    assert taper_factor(0.2, 12, 12) == pytest.approx(1.1)


def test_sd_fixed_taper_independent_of_horizon() -> None:
    s = _sd_series()
    model = SeasonalDrift(taper="fixed")
    assert model.id == "SD_FIXED"
    fitted = model.fit(s)
    full = model.predict(fitted, 12)
    for h in (1, 3, 7):
        assert [p.value for p in model.predict(fitted, h)] == [p.value for p in full[:h]]
    assert full[2].value == pytest.approx(112.0 * (1 + (1 / 11) * (1 - 0.5 * 2 / 11)))


def test_sd_rejects_small_denominator_and_missing() -> None:
    s = _sd_series()
    vals = list(s.values)
    vals[9:12] = [0.0, 0.0, 0.0]
    with pytest.raises(ModelRejected):
        SeasonalDrift().fit(Series("SFO", "x", s.months, tuple(vals)))
    vals = list(s.values)
    vals[9:12] = [1.0, 1.0, 1.0]  # positive but far below typical level
    with pytest.raises(ModelRejected):
        SeasonalDrift().fit(Series("SFO", "x", s.months, tuple(vals)))
    with pytest.raises(ModelRejected):
        SeasonalDrift().fit(with_missing(s, 22))
    fitted = SeasonalDrift().fit(with_missing(s, 14))  # base month for h=3 missing
    assert len(SeasonalDrift().predict(fitted, 2)) == 2
    with pytest.raises(ModelRejected):
        SeasonalDrift().predict(fitted, 3)


# -- RCSN ------------------------------------------------------------------------------------------------------------

def test_rcsn_constant_growth_exact_formula_without_calendar() -> None:
    s = make_series(48, growth=0.10, noise=0.0)
    model = RCSN(use_calendar=False)
    fitted = model.fit(s)
    assert fitted.state.mode == "ratio"
    assert fitted.state.ratio_raw == pytest.approx(1.10)
    assert fitted.state.ratio_shrunk == pytest.approx(1.07)
    pts = model.predict(fitted, 12)
    for h, p in enumerate(pts, start=1):
        expected = s.values[-12 + h - 1] * (1 + 0.07 * 0.85 ** ((h - 1) / 12))
        assert p.value == pytest.approx(expected)


def test_rcsn_constant_growth_close_to_truth() -> None:
    full = make_series(60, growth=0.10, noise=0.01)
    cutoff = full.months[48]
    truth = full.values[48:]
    model = RCSN()
    fitted = model.fit(full.until(cutoff))
    assert set(fitted.state.calendar_coef) <= set(FEATURE_NAMES)
    pts = model.predict(fitted, 12)
    for p, y in zip(pts, truth, strict=True):
        assert abs(p.value / y - 1) < 0.06
        assert math.isfinite(p.value) and p.value >= 0


def test_rcsn_clip_and_shrink() -> None:
    s = make_series(36, growth=0.5, noise=0.0)
    fitted = RCSN(use_calendar=False).fit(s)
    assert fitted.state.ratio_raw == pytest.approx(1.5)
    assert fitted.state.ratio_shrunk == pytest.approx(1 + 0.7 * 0.35)
    assert any("clipped" in w for w in fitted.warnings)
    p12 = RCSN(use_calendar=False).predict(fitted, 12)[11]
    assert p12.value == pytest.approx(s.values[-1] * (1 + 0.245 * 0.85 ** (11 / 12)))

    down = make_series(36, growth=-0.5, noise=0.0)
    fitted = RCSN(use_calendar=False).fit(down)
    assert fitted.state.ratio_shrunk == pytest.approx(1 - 0.7 * 0.25)


def test_rcsn_fallbacks() -> None:
    s = make_series(48, growth=0.10, noise=0.0)
    model = RCSN(use_calendar=False)
    # prior-year month for h=1 missing -> median of same month in earlier years
    fitted = model.fit(with_missing(s, 36))
    expected_base = float(np.median([s.values[24], s.values[12], s.values[0]]))
    assert model.predict(fitted, 1)[0].value == pytest.approx(expected_base * 1.07)
    assert any("same-month median" in w for w in fitted.warnings)

    # no valid recent pairs (recent 12 months all missing their year-earlier match) -> plain seasonal baseline
    no_pairs = with_missing(s, *range(24, 36))
    fitted = model.fit(no_pairs)
    assert fitted.state.mode == "seasonal"
    assert model.predict(fitted, 1)[0].value == pytest.approx(s.values[36])

    # low denominator -> additive damped difference divided by the actual pair count
    vals = list(s.values)
    vals[33:36] = [0.0, 0.0, 0.0]
    low = Series("SFO", "x", s.months, tuple(vals))
    fitted = model.fit(low)
    assert fitted.state.mode == "additive"
    d = sum(s.values[45:48]) / 3
    assert fitted.state.additive_diff == pytest.approx(d)


def test_rcsn_never_negative() -> None:
    months = tuple(add_months(date(2020, 1, 1), i) for i in range(36))
    vals = [100.0] * 24 + [5.0] * 12
    vals[11] = 0.0
    model = RCSN(use_calendar=False)
    fitted = model.fit(Series("SFO", "x", months, tuple(vals)))
    assert all(p.value >= 0 for p in model.predict(fitted, 12))


# -- shared behaviour ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.id)
def test_horizon_bounds(model) -> None:
    fitted = model.fit(make_series(48))
    for bad in (0, 13, -1):
        with pytest.raises(ValueError):
            model.predict(fitted, bad)
    assert len(model.predict(fitted, 12)) == 12


@pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.id)
def test_too_short_rejected(model) -> None:
    with pytest.raises(ModelRejected):
        model.fit(make_series(model.min_history - 1))
    with pytest.raises(ModelRejected):
        model.fit(make_series(0))


@pytest.mark.parametrize("model", ALL_MODELS, ids=lambda m: m.id)
def test_no_leakage(model) -> None:
    full = make_series(72, growth=0.05)
    cutoff = full.months[50]
    alt_vals = list(full.values[:50]) + [v * 3 for v in full.values[50:]]  # wildly different future
    alt = Series("SFO", full.measure, full.months, tuple(alt_vals))
    a = model.predict(model.fit(full.until(cutoff)), 12)
    b = model.predict(model.fit(alt.until(cutoff)), 12)
    c = model.predict(model.fit(Series("SFO", full.measure, full.months[:50], full.values[:50])), 12)
    assert [p.value for p in a] == [p.value for p in b] == [p.value for p in c]
    assert a[0].month == cutoff
