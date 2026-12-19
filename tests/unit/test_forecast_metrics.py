import math
import random
from datetime import date

import pytest

from airport_intel.application.forecasting import metrics
from airport_intel.application.forecasting.profile import profile, seasonality_strength
from airport_intel.application.forecasting.types import Series


def months(n: int, start: date = date(2018, 1, 1)) -> tuple[date, ...]:
    return tuple(date(start.year + (start.month - 1 + k) // 12, (start.month - 1 + k) % 12 + 1, 1) for k in range(n))


def synthetic(n: int = 72, seed: int = 7, noise: float = 0.02) -> Series:
    rng = random.Random(seed)
    values = tuple(
        1000 * (1 + 0.005 * t) * (1 + 0.25 * math.sin(2 * math.pi * t / 12)) * (1 + rng.gauss(0, noise))
        for t in range(n)
    )
    return Series("SFO", "enplaned_passengers", months(n), values)


# ---- metrics -------------------------------------------------------------------------------------------------


def test_wape_mae_bias_basic():
    y, p = [100, 200, 100], [110, 180, 100]
    assert metrics.wape(y, p) == pytest.approx(30 / 400)
    assert metrics.mae(y, p) == pytest.approx(10)
    assert metrics.bias(y, p) == pytest.approx(-10 / 400)  # negative = under-forecast


def test_missing_actuals_are_skipped_not_zero():
    assert metrics.wape([100, None, 100], [110, 5000, 90]) == pytest.approx(20 / 200)
    assert metrics.mae([None, 10], [99, 12]) == pytest.approx(2)
    assert metrics.wape([None, None], [1, 2]) is None
    assert metrics.mae([None], [1]) is None


def test_zero_denominators_return_none():
    assert metrics.wape([0, 0], [1, 2]) is None
    assert metrics.bias([0, 0], [1, 2]) is None
    assert metrics.mae([0, 0], [1, 3]) == pytest.approx(2)


def test_length_mismatch_raises():
    with pytest.raises(ValueError):
        metrics.wape([1, 2], [1])


def test_mase_and_rmsse_use_training_seasonal_naive_scale():
    train = [10.0] * 12 + [12.0] * 12  # lag-12 diffs all 2 -> MAE scale 2, MSE scale 4
    assert metrics.seasonal_naive_scale(train) == pytest.approx(2)
    assert metrics.seasonal_naive_scale(train, squared=True) == pytest.approx(4)
    assert metrics.mase([10, 10], [14, 6], train) == pytest.approx(4 / 2)
    assert metrics.rmsse([10, 10], [14, 6], train) == pytest.approx(math.sqrt(16 / 4))


def test_mase_guards_zero_scale_and_short_training():
    assert metrics.mase([1], [2], [5.0] * 24) is None  # perfectly repeating history: scale 0
    assert metrics.mase([1], [2], [5.0] * 12) is None  # no lag-12 pair
    assert metrics.rmsse([1], [2], [1.0] * 11) is None
    train = [None] * 12 + [3.0] * 12  # every pair has a missing side
    assert metrics.seasonal_naive_scale(train) is None


# ---- profile -------------------------------------------------------------------------------------------------


def test_profile_counts_and_strong_seasonality():
    p = profile(synthetic())
    assert (p.history_length, p.observed_months, p.missing_count, p.zero_count) == (72, 72, 0, 0)
    assert not p.all_zero and not p.all_missing
    assert p.seasonality_strength is not None and p.seasonality_strength > 0.9
    assert p.anomaly_candidates == ()


def test_seasonality_strength_low_for_noise():
    rng = random.Random(3)
    s = Series("X", "m", months(60), tuple(1000 + rng.gauss(0, 50) for _ in range(60)))
    strength = seasonality_strength(s)
    assert strength is not None and strength < 0.4


def test_anomaly_is_flagged_but_series_unchanged():
    base = synthetic()
    values = list(base.values)
    values[40] = values[40] * 0.3  # a one-off collapse
    s = Series(base.airport_code, base.measure, base.months, tuple(values))
    p = profile(s)
    assert [c.month for c in p.anomaly_candidates] == [s.months[40]]
    assert p.anomaly_candidates[0].robust_z < 0
    assert s.values[40] == values[40]  # flags only, never a mask
    assert p.observed_months == 72


def test_recovery_year_is_not_wholesale_flagged():
    # 2020 collapse, then a recovery: the profile may flag the collapse but must not flag a whole recovery year
    rng = random.Random(11)
    vals = []
    for t, m in enumerate(months(72)):
        level = {2020: 200.0, 2021: 600.0, 2022: 850.0}.get(m.year, 1000.0)
        vals.append(level * (1 + 0.2 * math.sin(2 * math.pi * t / 12)) * (1 + rng.gauss(0, 0.02)))
    p = profile(Series("SFO", "m", months(72), tuple(vals)))
    assert any(c.month.year == 2020 for c in p.anomaly_candidates)
    assert [c for c in p.anomaly_candidates if c.month.year == 2023] == []


def test_profile_all_zero_and_all_missing_and_gaps():
    zero = profile(Series("X", "m", months(24), (0.0,) * 24))
    assert zero.all_zero and zero.zero_count == 24 and zero.seasonality_strength is None
    assert any("zero baseline" in n for n in zero.notes)

    missing = profile(Series("X", "m", months(24), (None,) * 24))
    assert missing.all_missing and not missing.all_zero and missing.missing_count == 24
    assert any("insufficient data" in n for n in missing.notes)

    vals = list(synthetic(48).values)
    vals[5] = vals[30] = None
    gappy = profile(Series("X", "m", months(48), tuple(vals)))
    assert gappy.missing_count == 2 and gappy.observed_months == 46
    assert gappy.seasonality_strength is not None  # computed from the complete stretches

    empty = profile(Series("X", "m", (), ()))
    assert empty.history_length == 0 and empty.all_missing and empty.first_month is None
