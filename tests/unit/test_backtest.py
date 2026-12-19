import math
import random
import statistics
from dataclasses import replace
from datetime import date

import pytest

from airport_intel.application.forecasting.backtest import (
    BacktestResult,
    FoldResult,
    add_months,
    backtest,
    summarise,
    training_window,
)
from airport_intel.application.forecasting.champion import ChampionPolicy, choose_champion
from airport_intel.application.forecasting.types import Fitted, ForecastPoint, ModelRejected, Series


def months(n: int, start: date = date(2018, 1, 1)) -> tuple[date, ...]:
    return tuple(add_months(start, k) for k in range(n))


def synthetic(n: int = 72, seed: int = 7) -> Series:
    rng = random.Random(seed)
    values = tuple(
        1000 * (1 + 0.01 * t) * (1 + 0.25 * math.sin(2 * math.pi * t / 12)) * (1 + rng.gauss(0, 0.02))
        for t in range(n)
    )
    return Series("SFO", "enplaned_passengers", months(n), values)


# ---- tiny fake models implementing the Forecaster protocol ---------------------------------------------------


class FakeSN:
    """Repeat the value 12 months before; rejects when that month is missing."""

    id, min_history = "SN", 12

    def fit(self, train: Series) -> Fitted:
        return Fitted(self.id, train.months[-1], state=train.values[-12:])

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        out = []
        for h in range(horizon):
            v = fitted.state[h]
            if v is None:
                raise ModelRejected(self.id, "matched month missing")
            out.append(ForecastPoint(add_months(fitted.train_end, h + 1), v))
        return out


class FakeGrowth(FakeSN):
    """SN times the year-on-year growth of the last 12 months: better on a trending series."""

    id = "SD"
    min_history = 24

    def fit(self, train: Series) -> Fitted:
        last, prev = train.values[-12:], train.values[-24:-12]
        g = sum(v for v in last if v is not None) / sum(v for v in prev if v is not None)
        return Fitted(self.id, train.months[-1], state=tuple(None if v is None else v * g for v in last))


class Constant:
    """Predicts a fixed value (or the training mean)."""

    def __init__(self, model_id: str = "MEAN", value: float | None = None, min_history: int = 1):
        self.id, self.value, self.min_history = model_id, value, min_history

    def fit(self, train: Series) -> Fitted:
        observed = [v for v in train.values if v is not None]
        level = self.value if self.value is not None else statistics.fmean(observed)
        return Fitted(self.id, train.months[-1], state=level)

    def predict(self, fitted: Fitted, horizon: int) -> list[ForecastPoint]:
        return [ForecastPoint(add_months(fitted.train_end, h + 1), fitted.state) for h in range(horizon)]


class Recorder(Constant):
    """Records every training window and normalises by the training median inside the fold."""

    def __init__(self):
        super().__init__("REC")
        self.seen: list[tuple[date, ...]] = []
        self.scales: list[float] = []

    def fit(self, train: Series) -> Fitted:
        self.seen.append(train.months)
        scale = statistics.median(v for v in train.values if v is not None)
        self.scales.append(scale)
        return Fitted(self.id, train.months[-1], state=scale)


class Raises(Constant):
    def __init__(self, exc: Exception, model_id: str = "BAD"):
        super().__init__(model_id)
        self.exc = exc

    def fit(self, train: Series) -> Fitted:
        raise self.exc


class SlowFit(Constant):
    def __init__(self, clock: list[float]):
        super().__init__("SLOW")
        self.clock = clock

    def fit(self, train: Series) -> Fitted:
        self.clock[0] += 11.0
        return super().fit(train)


def fake_clock(state: list[float]):
    return lambda: state[0]


# ---- backtest ------------------------------------------------------------------------------------------------


def test_rolling_window_folds_and_complete_windows():
    s = synthetic(72)
    r = backtest(s, [FakeSN(), Constant()], first_origin=date(2021, 1, 1), last_origin=date(2023, 12, 1))
    assert r.origins[0] == date(2021, 1, 1) and r.origins[-1] == date(2023, 12, 1) and len(r.origins) == 36
    sn = r.summaries["SN"]
    assert sn.folds_total == 36 and sn.folds_evaluated == 36 and sn.folds_rejected == 0
    assert sn.one_step_samples == 36
    # data ends Dec 2023: origins Jan 2021..Jan 2023 have all 12 actuals
    assert sn.full_windows == 25 and sn.full_samples == 300
    assert all(f.train_end == add_months(f.origin, -1) for f in r.folds)
    assert all(len(f.actuals) == 12 for f in r.folds)
    assert {f.train_start for f in r.folds if f.origin == date(2022, 1, 1)} == {date(2019, 1, 1)}  # 36 months
    for key in ("one_step_wape", "full_wape", "full_mae", "full_bias", "full_mase"):
        assert getattr(sn, key) is not None
    assert 0 < sn.full_wape < 0.2


def test_expanding_window_starts_at_the_beginning():
    s = synthetic(60)
    rec = Recorder()
    backtest(s, [rec], first_origin=date(2021, 1, 1), last_origin=date(2021, 3, 1), window="expanding")
    assert [w[0] for w in rec.seen] == [date(2018, 1, 1)] * 3
    assert [len(w) for w in rec.seen] == [36, 37, 38]


def test_no_leakage_and_normalisation_inside_folds():
    s = synthetic(72)
    rec = Recorder()
    r = backtest(s, [rec], first_origin=date(2020, 6, 1), last_origin=date(2023, 12, 1), horizon=12)
    assert len(rec.seen) == len(r.origins)
    for origin, seen, scale in zip(r.origins, rec.seen, rec.scales, strict=True):
        assert max(seen) < origin
        assert max(seen) == add_months(origin, -1)
        expected = training_window(s, origin, "rolling", 36)
        assert seen == expected.months
        assert scale == statistics.median(v for v in expected.values if v is not None)


def test_model_reporting_future_train_end_is_rejected_as_leakage():
    class Cheat(Constant):
        def fit(self, train: Series) -> Fitted:
            return Fitted(self.id, add_months(train.months[-1], 1), state=1.0)

    r = backtest(synthetic(48), [Cheat("CHEAT")], first_origin=date(2021, 1, 1), last_origin=date(2021, 1, 1))
    assert r.folds[0].rejection.startswith("leakage")


@pytest.mark.parametrize(
    ("model", "reason"),
    [
        (Constant("NAN", math.nan), "invalid prediction"),
        (Constant("NEG", -5.0), "invalid prediction"),
        (Constant("INF", math.inf), "invalid prediction"),
        (Raises(ModelRejected("BAD", "no convergence")), "fit rejected: no convergence"),
        (Raises(RuntimeError("boom")), "fit failed: RuntimeError"),
    ],
)
def test_invalid_output_is_rejected_never_zero(model, reason):
    r = backtest(synthetic(48), [model, FakeSN()], first_origin=date(2021, 1, 1), last_origin=date(2021, 6, 1))
    bad = r.folds_for(model.id)
    assert all(f.rejection and f.rejection.startswith(reason) for f in bad)
    assert all(f.predictions == () for f in bad)
    s = r.summaries[model.id]
    assert s.folds_evaluated == 0 and s.folds_rejected == 6 and s.full_wape is None and s.one_step_wape is None
    assert r.summaries["SN"].folds_evaluated == 6  # one bad model does not stop the others


def test_wrong_length_or_months_rejected():
    class Short(Constant):
        def predict(self, fitted, horizon):
            return super().predict(fitted, horizon)[:-1]

    class Shifted(Constant):
        def predict(self, fitted, horizon):
            return [replace(p, month=add_months(p.month, 1)) for p in super().predict(fitted, horizon)]

    r = backtest(synthetic(48), [Short("SHORT"), Shifted("SHIFT")], first_origin=date(2021, 1, 1),
                 last_origin=date(2021, 1, 1))
    assert "expected 12" in r.folds_for("SHORT")[0].rejection
    assert "months" in r.folds_for("SHIFT")[0].rejection


def test_slow_fit_rejected():
    state = [0.0]
    r = backtest(synthetic(48), [SlowFit(state)], first_origin=date(2021, 1, 1), last_origin=date(2021, 2, 1),
                 clock=fake_clock(state))
    assert all("limit 10 s" in f.rejection for f in r.folds)


def test_horizon_and_arguments_validated():
    s = synthetic(48)
    with pytest.raises(ValueError):
        backtest(s, [FakeSN()], first_origin=date(2021, 1, 1), last_origin=date(2021, 1, 1), horizon=13)
    with pytest.raises(ValueError):
        backtest(s, [FakeSN()], first_origin=date(2021, 1, 1), last_origin=date(2021, 1, 1), horizon=0)
    with pytest.raises(ValueError):
        backtest(s, [FakeSN()], first_origin=date(2021, 1, 1), last_origin=date(2021, 1, 1), window="weekly")
    with pytest.raises(ValueError):
        backtest(s, [FakeSN()], first_origin=date(2021, 2, 1), last_origin=date(2021, 1, 1))
    with pytest.raises(ValueError):
        backtest(s, [FakeSN(), FakeSN()], first_origin=date(2021, 1, 1), last_origin=date(2021, 1, 1))


def test_one_step_horizon():
    r = backtest(synthetic(48), [FakeSN()], first_origin=date(2020, 1, 1), last_origin=date(2021, 12, 1), horizon=1)
    s = r.summaries["SN"]
    assert s.one_step_samples == 24 and s.full_windows == 24 and s.one_step_wape == s.full_wape


def test_deterministic():
    s = synthetic(72)
    a = backtest(s, [FakeSN(), FakeGrowth()], first_origin=date(2021, 1, 1), last_origin=date(2023, 12, 1))
    b = backtest(s, [FakeSN(), FakeGrowth()], first_origin=date(2021, 1, 1), last_origin=date(2023, 12, 1))
    assert a.summaries == b.summaries  # summaries hold metrics only, not timings
    assert [(f.origin, f.model_id, f.predictions, f.rejection) for f in a.folds] == [
        (f.origin, f.model_id, f.predictions, f.rejection) for f in b.folds
    ]


def test_all_zero_series():
    s = Series("X", "m", months(48), (0.0,) * 48)
    r = backtest(s, [FakeSN()], first_origin=date(2021, 1, 1), last_origin=date(2021, 12, 1))
    sn = r.summaries["SN"]
    assert sn.folds_evaluated == 12 and sn.full_wape is None and sn.full_bias is None and sn.full_mase is None
    assert sn.full_mae == 0
    d = choose_champion(r)
    assert d.champion_id == "SN" and d.status == "baseline_fallback"


def test_all_missing_series():
    s = Series("X", "m", months(48), (None,) * 48)
    r = backtest(s, [FakeSN(), Constant()], first_origin=date(2021, 1, 1), last_origin=date(2021, 12, 1))
    assert all(f.rejection.startswith("insufficient history") for f in r.folds)
    d = choose_champion(r)
    assert d.champion_id is None and d.status == "no_forecast"


def test_thirteen_month_series_has_no_full_windows():
    s = synthetic(13)
    r = backtest(s, [FakeSN()], first_origin=s.months[1], last_origin=s.months[-1])
    sn = r.summaries["SN"]
    assert sn.folds_evaluated == 1 and sn.full_windows == 0 and sn.one_step_samples == 1
    d = choose_champion(r)
    assert d.status == "baseline_fallback" and d.champion_id == "SN"
    assert "not validated" in d.reason


def test_missing_months_inside_series():
    vals = list(synthetic(72).values)
    vals[50] = None  # Mar 2022
    s = Series("SFO", "m", months(72), tuple(vals))
    r = backtest(s, [FakeSN()], first_origin=date(2021, 1, 1), last_origin=date(2023, 12, 1))
    folds = {f.origin: f for f in r.folds}
    # the missing month is an actual: windows covering it are not complete but still give h=1 where possible
    assert not folds[date(2022, 1, 1)].complete and folds[date(2022, 1, 1)].evaluated
    assert folds[date(2022, 3, 1)].actuals[0] is None
    # a year later SN needs Mar 2022 as its matched month and rejects; never a zero
    assert folds[date(2023, 3, 1)].rejection == "predict rejected: matched month missing"
    sn = r.summaries["SN"]
    assert sn.folds_rejected > 0 and sn.one_step_samples == sn.folds_evaluated - 1


# ---- champion ------------------------------------------------------------------------------------------------


def _folds(model_id: str, wape: float, bias: float, n: int = 10, start: date = date(2023, 1, 1)) -> list[FoldResult]:
    """n complete 12-month folds with actuals 100: six points over by u, six under by d."""
    u, d = 100 * (wape + bias), 100 * (wape - bias)
    preds = tuple([100 + u] * 6 + [100 - d] * 6)
    return [
        FoldResult(add_months(start, k), model_id, 12, None, None, 36, preds, (100.0,) * 12, 0.0)
        for k in range(n)
    ]


def _result(*groups: list[FoldResult]) -> BacktestResult:
    folds = [f for g in groups for f in g]
    ids = list(dict.fromkeys(f.model_id for f in folds))
    return BacktestResult(
        "SFO", "m", "rolling", 36, 12, tuple(sorted({f.origin for f in folds})), tuple(folds),
        {m: summarise(m, [f for f in folds if f.model_id == m]) for m in ids},
    )


def test_lowest_wape_wins_when_clearly_better():
    d = choose_champion(_result(_folds("SN", 0.07, 0.01), _folds("RCSN", 0.04, 0.01)))
    assert d.champion_id == "RCSN" and d.status == "selected"
    assert "lowest" in d.reason and "Baseline SN" in d.reason
    assert {c.model_id for c in d.candidates} == {"SN", "RCSN"}
    assert next(c for c in d.candidates if c.model_id == "SN").full_wape == pytest.approx(0.07)


def test_simpler_model_within_tolerance_preferred():
    d = choose_champion(_result(_folds("STL_ETS", 0.050, 0.010), _folds("SD", 0.053, 0.015)))
    assert d.champion_id == "SD" and "simpler" in d.reason


def test_simpler_model_with_materially_worse_bias_not_preferred():
    d = choose_champion(_result(_folds("STL_ETS", 0.050, 0.000), _folds("SD", 0.053, 0.040)))
    assert d.champion_id == "STL_ETS"
    d = choose_champion(_result(_folds("STL_ETS", 0.050, 0.000), _folds("SD", 0.053, 0.040)),
                        ChampionPolicy(bias_tolerance_pp=5.0))
    assert d.champion_id == "SD"


def test_baseline_win_is_explained():
    d = choose_champion(_result(_folds("SN", 0.05, 0.0), _folds("RCSN", 0.048, 0.0)))
    assert d.champion_id == "SN" and "baseline won" in d.reason


def test_frequently_rejected_model_is_ineligible_and_kept_in_candidates():
    rcsn = _folds("RCSN", 0.01, 0.0)
    rcsn = [replace(f, predictions=(), rejection="fit rejected: x") if i < 3 else f for i, f in enumerate(rcsn)]
    d = choose_champion(_result(_folds("SN", 0.07, 0.0), rcsn))
    assert d.champion_id == "SN"
    rc = next(c for c in d.candidates if c.model_id == "RCSN")
    assert not rc.eligible and "7 of 10" in rc.ineligible_reason and "Not eligible: RCSN" in d.reason


def test_models_compared_on_common_windows_only():
    # SD misses 1 of 10 folds (still eligible at 90%): SN is scored on the same 9 windows
    sd = [replace(f, predictions=(), rejection="r") if i == 0 else f for i, f in enumerate(_folds("SD", 0.03, 0.0))]
    d = choose_champion(_result(_folds("SN", 0.07, 0.0), sd))
    assert len(d.common_origins) == 9
    assert all(c.common_windows == 9 for c in d.candidates)


def test_end_to_end_on_trending_series_picks_growth_model():
    s = synthetic(84)
    r = backtest(s, [FakeSN(), FakeGrowth(), Constant()], first_origin=date(2022, 1, 1), last_origin=date(2024, 12, 1))
    d = choose_champion(r)
    assert r.summaries["SD"].full_wape < r.summaries["SN"].full_wape
    assert d.champion_id == "SD" and d.status == "selected"
    assert len(d.common_origins) == r.summaries["SN"].full_windows == 25
