from decimal import Decimal

import pytest

from airport_intel.application.analytics.statistics import (
    DelayTotals,
    cancellation_rate,
    delay_rate,
    mean_delay,
    mean_delay_when_delayed,
    scheduled_shortfall,
    seat_occupancy,
)


def test_occupancy_is_a_ratio_of_sums():
    # 90/100 and 10/900: the mean of the two ratios would be about 0.46.
    m = seat_occupancy(90 + 10, 100 + 900, evidence_ids=["e"])
    assert (m.value, m.numerator, m.denominator, m.evidence_ids) == (Decimal("0.1"), 100, 1000, ["e"])


@pytest.mark.parametrize("scheduled, performed, value, notes",
                         [(100, 90, 10, 1), (90, 100, -10, 2), (5, 5, 0, 1)])
def test_shortfall_is_signed_and_flagged(scheduled, performed, value, notes):
    m = scheduled_shortfall(scheduled, performed)
    assert m.value == value and len(m.caveats) == notes
    assert f"Scheduled {scheduled}, performed {performed}" in m.caveats[0]


def test_delay_kpis_use_their_own_denominators():
    # Delays of -10, 5, 20 and 40 minutes.
    t = DelayTotals(eligible=4, delayed=2, late_minutes=Decimal(65), delayed_minutes=Decimal(60))
    assert delay_rate("arrival", t).value == Decimal("0.5")
    assert mean_delay("arrival", t).value == Decimal("16.25")
    m = mean_delay_when_delayed("departure", t)
    assert (m.metric_id, m.value, m.unit) == ("departure_mean_delay_when_delayed", 30, "minutes")


def test_cancellation_rate_matches_the_measured_lax_example():
    assert round(cancellation_rate(158, 15157).value * 100, 2) == Decimal("1.04")


def test_no_flights_gives_missing_not_zero():
    none = DelayTotals(0, 0, None, None)
    on_time = DelayTotals(eligible=3, delayed=0, late_minutes=Decimal(0), delayed_minutes=Decimal(0))
    missing = [seat_occupancy(0, 0), cancellation_rate(0, 0), scheduled_shortfall(None, 3),
               delay_rate("arrival", none), mean_delay("arrival", none),
               mean_delay_when_delayed("arrival", on_time)]
    assert all(m.value is None and m.state == "missing" and m.caveats for m in missing)
    assert mean_delay("arrival", on_time).value == delay_rate("arrival", on_time).value == 0
