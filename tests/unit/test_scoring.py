from decimal import Decimal as D

import pytest

from airport_intel.domain.scoring import SCREEN_V1, SCREEN_V1_REDUCED, Indicator, Policy, rank


def values(g="0.10", u="0.80", f="0.03", d="0.20"):
    return {k: None if v is None else D(v) for k, v in zip(("growth", "occupancy", "forecast", "delay"),
                                                              (g, u, f, d), strict=True)}


def test_normalisation_is_fixed_and_clipped():
    i = Indicator("x", "x", D(1), D("0.70"), D("0.95"))
    assert [i.normalize(D(v)) for v in ("0.5", "0.70", "0.825", "0.95", "1.2")] == [0, 0, 50, 100, 100]


def test_missing_input_gives_no_score_and_no_redistribution():
    assert SCREEN_V1.contributions(values(d=None)) is None
    assert SCREEN_V1_REDUCED.contributions(values(d=None)) is not None
    assert rank(SCREEN_V1, {1: values(d=None), 2: values()}) == [(2, sum(SCREEN_V1.contributions(values()).values()))]


def test_contributions_sum_to_score_within_bounds():
    for v in (values(), values("-1", "0", "-1", "0"), values("9", "1", "9", "1")):
        score = sum(SCREEN_V1.contributions(v).values())
        assert 0 <= score <= 100
    assert sum(SCREEN_V1.contributions(values("9", "1", "9", "1")).values()) == 100


def test_ties_are_broken_by_airport_id_and_ranking_is_repeatable():
    c = {7: values(), 3: values(), 5: values(g="0.12")}
    assert [a for a, _ in rank(SCREEN_V1, c)] == [5, 3, 7]
    assert rank(SCREEN_V1, c) == rank(SCREEN_V1, dict(reversed(c.items())))


def test_weights_must_add_up_and_sensitivity_variants_stay_valid():
    with pytest.raises(ValueError):
        Policy("bad", (Indicator("x", "x", D("0.6"), D(0), D(1)),))
    for i in SCREEN_V1.indicators:
        variant = SCREEN_V1.emphasising(i.key)
        assert sum(x.weight for x in variant.indicators) == 1
        assert next(x.weight for x in variant.indicators if x.key == i.key) == D("0.5")
