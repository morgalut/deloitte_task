"""Region-wide screening must not silently omit unloaded states."""
from datetime import date
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest

from airport_intel.application.compare_airports import compare_airports
from airport_intel.application.demand_analysis import analyze_demand
from airport_intel.application.ports import Punctuality, Traffic
from airport_intel.application.rank_airports import rank_airports
from airport_intel.domain.airport import NEW_ENGLAND, Airport
from airport_intel.domain.errors import PeriodNotCovered
from airport_intel.domain.metrics import DelayTotals


def repo_with(states=NEW_ENGLAND):
    repo = Mock()
    repo.snapshot_status.return_value = {"coverage": {"sources": {"BTS_T100": {"partitions": [
        {"key": f"{state}-{year}", "first": f"{year}-01-01", "last": f"{year}-12-01"}
        for state in states for year in (2024, 2025)
    ]}}}}
    airport = Airport(1, "BDL", "Bradley", "Windsor Locks", "CT")
    repo.list_airports.return_value = [airport]
    repo.get_airport.return_value = airport
    repo.covered_months.side_effect = lambda sid, src, aid, start, end: (
        (end.year - start.year) * 12 + end.month - start.month)
    repo.monthly_traffic.side_effect = lambda sid, ids, start, end: [
        Traffic(1, start, 100000 if start.year == 2024 else 120000, 140000, 1000, 1000, 1000, 0)]
    repo.punctuality.return_value = {1: Punctuality(
        1, 1000, 0, DelayTotals(1000, 100, Decimal(1500), Decimal(1500)))}
    repo.official_enplanements.return_value = {("BDL", 2025): 100000, ("BDL", 2030): 120000}
    repo.evidence.return_value = []
    repo.delay_minutes_by_cause.return_value = {}
    repo.cancellations_by_reason.return_value = {}
    repo.verified_facts.return_value = []
    return repo


def test_missing_states_are_named_in_the_partial_ranking():
    repo = repo_with(["CT"])
    result = rank_airports(repo, snapshot_id=uuid4())
    assert result.status == "partial"
    assert result.scope.parameters["missing_states"] == "MA, ME, NH, RI, VT"
    assert "only CT airports are ranked" in result.summary
    assert all(f"{state} (2024 and 2025)" in result.limitations[0] for state in NEW_ENGLAND if state != "CT")


def test_partial_year_is_reported_even_when_the_state_has_no_airport_in_the_universe():
    repo = repo_with()
    parts = repo.snapshot_status.return_value["coverage"]["sources"]["BTS_T100"]["partitions"]
    next(p for p in parts if p["key"] == "VT-2025")["last"] = "2025-11-01"
    result = rank_airports(repo, snapshot_id=uuid4())
    assert result.scope.parameters["missing_state_years"] == "VT (2025)"


def test_region_with_no_covered_states_cannot_be_ranked():
    with pytest.raises(PeriodNotCovered, match="no complete BTS T-100"):
        rank_airports(repo_with([]), snapshot_id=uuid4())


def test_complete_region_uses_the_requested_snapshot_manifest():
    repo = repo_with()
    snapshot = uuid4()
    result = rank_airports(repo, snapshot_id=snapshot)
    assert result.table.rows[0]["airport"] == "BDL"
    repo.snapshot_status.assert_called_once_with(snapshot)


@pytest.mark.parametrize("available,state", [(True, "forecast"), (False, "missing")])
def test_official_future_growth_is_never_labeled_observed(available, state):
    repo = repo_with()
    if not available:
        repo.official_enplanements.return_value = {}
    result = analyze_demand(repo, snapshot_id=uuid4(), airport_code="BDL", start=date(2025, 1, 1),
                            end_exclusive=date(2026, 1, 1))
    metric = next(m for m in result.metrics if m.metric_id == "faa_forecast_growth")
    assert metric.state == state
    assert (metric.value is None) == (not available)


@pytest.mark.parametrize("flown,words", [(990, "10 fewer than scheduled (1.0%)"),
                                         (1010, "10 more than scheduled (1.0%)"),
                                         (1000, "as many as scheduled.")])
def test_departures_against_the_schedule_read_naturally(flown, words):
    repo = repo_with()
    repo.monthly_traffic.side_effect = lambda sid, ids, start, end: [
        Traffic(1, start, 120000, 140000, flown, 1000, flown, 0)]
    result = analyze_demand(repo, snapshot_id=uuid4(), airport_code="BDL", start=date(2025, 1, 1),
                            end_exclusive=date(2026, 1, 1))
    assert words in result.summary and "-" not in result.summary.split("Departing flights")[0]


def test_cancelled_flights_do_not_count_as_flown_departures_with_delay_records():
    repo = repo_with()
    # 1,040 reported, 40 of them cancelled, against 1,000 flown: complete coverage, not 104%.
    repo.punctuality.return_value = {1: Punctuality(
        1, 1040, 40, DelayTotals(1000, 100, Decimal(1500), Decimal(1500)))}
    result = compare_airports(repo, snapshot_id=uuid4(), airport_codes=["BDL", "BOS"], start=date(2025, 1, 1),
                              end_exclusive=date(2026, 1, 1))
    assert [r["coverage"] for r in result.table.rows] == [1.0, 1.0]
    assert "All airports are measured" in " ".join(result.assumptions)


def test_ranking_delay_gate_uses_flown_departures():
    repo = repo_with()
    # 510 reported but 490 flown of 1,000: below the half that a delay rate needs.
    repo.punctuality.return_value = {1: Punctuality(
        1, 510, 20, DelayTotals(490, 100, Decimal(1500), Decimal(1500)))}
    assert rank_airports(repo, snapshot_id=uuid4()).table.rows == []
