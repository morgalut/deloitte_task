"""Project size that fees of extra passengers could repay, checked by hand."""
from decimal import Decimal

import pytest

from airport_intel.agent.plan import Plan
from airport_intel.application.rank_airports import rank_airports, resolve_region
from airport_intel.domain.airport import NEW_ENGLAND
from airport_intel.domain.errors import AnalysisError, InvalidQuery
from airport_intel.domain.investment import Investment, repayable
from airport_intel.presentation.api.deps import RankRequest, plan_of
from tests.unit.test_rank_coverage import SID, FakeRepo

FIVE = {2025: 1000, 2026: 1100, 2027: 1200, 2028: 1300, 2029: 1400, 2030: 1500}
ALL_YEARS = tuple(range(2025, 2046))


def test_without_interest_the_fees_are_simply_added():
    r = repayable(FIVE, 2025, Investment(fee_usd=2, years=5, interest_percent=0))
    assert r.amounts == {"low": 1500, "middle": 3000, "high": 4500}  # (100+200+300+400+500) * 2
    assert r.extra_passengers == 500 and r.per_passenger == 3


def test_interest_makes_later_fees_worth_less():
    r = repayable({**FIVE, 2026: 1000, 2027: 1000, 2028: 1000, 2029: 1000}, 2025,
                  Investment(fee_usd=1, years=5, interest_percent=10))
    assert round(r.amounts["middle"], 4) == round(Decimal(500) / Decimal("1.1") ** 5, 4)


def test_growth_share_scales_and_a_decline_is_not_negative():
    half = repayable(FIVE, 2025, Investment(fee_usd=2, years=5, interest_percent=0, growth_percent=50))
    assert half.amounts["middle"] == 1500
    falling = repayable({y: 1000 - (y - 2025) for y in FIVE}, 2025, Investment(years=5))
    assert falling.amounts["middle"] == 0 and falling.extra_passengers == 0


@pytest.mark.parametrize("gap", [2025, 2027, 2030])
def test_a_missing_forecast_year_is_unknown_not_zero(gap):
    assert repayable({y: v for y, v in FIVE.items() if y != gap}, 2025, Investment(years=5)) is None


@pytest.mark.parametrize("wrong,words", [({"fee_usd": 4.51}, "legal maximum"), ({"fee_usd": 0}, "legal maximum"),
                                         ({"years": 31}, "5 and 30"), ({"interest_percent": -1}, "0% and 15%"),
                                         ({"growth_percent": 151}, "10% and 150%")])
def test_values_outside_the_limits_are_explained(wrong, words):
    assert words in Investment(**wrong).problem()
    with pytest.raises(InvalidQuery, match=words):
        rank_airports(FakeRepo(NEW_ENGLAND), snapshot_id=SID, investment=Investment(**wrong))


def test_the_assumptions_never_change_the_score():
    repo = FakeRepo(NEW_ENGLAND, taf_years=ALL_YEARS)
    a = rank_airports(repo, snapshot_id=SID)
    b = rank_airports(repo, snapshot_id=SID, investment=Investment(fee_usd=1, years=10, interest_percent=0))
    assert a.table == b.table and a.sections[0] == b.sections[0] and a.sections[2] != b.sections[2]
    assert b.scope.parameters["fee_usd"] == 1 and "$1.00" in b.summary and "not profit" in b.summary
    assert [m.state for m in a.metrics if m.metric_id.startswith("fee_funded")] == ["scenario"] * 3
    assert any(e.id == "LAW:49USC40117" for e in a.evidence)


def test_missing_years_show_as_not_available():
    r = rank_airports(FakeRepo(NEW_ENGLAND, taf_years=(2025, 2030)), snapshot_id=SID)
    assert all(row["middle"] is None for row in r.sections[2].table.rows) and "could repay" not in r.summary


@pytest.mark.parametrize("asked,states", [("california", ("CA",)), ("ak", ("AK",)), ("New England", NEW_ENGLAND)])
def test_regions_by_name_or_code(asked, states):
    assert resolve_region(asked)[1] == states


def test_the_whole_country_means_the_loaded_states_and_others_are_refused():
    assert len(resolve_region("United States")[1]) == 8
    with pytest.raises(AnalysisError, match="California.*all loaded states"):
        resolve_region("Texas")


def test_the_request_becomes_the_same_plan_the_model_makes():
    request = {"tool": "rank", "args": {"region": "California", "investment": {"fee_usd": 3, "years": 15}}}
    plan = plan_of(RankRequest.model_validate(request))
    assert plan == Plan(intent="rank", region="California", investment=Investment(fee_usd=3, years=15))
