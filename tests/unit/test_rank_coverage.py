"""Regional coverage of the New England ranking, with an in-memory repository."""
from decimal import Decimal

import pytest

from airport_intel.application.ports import Punctuality, Traffic
from airport_intel.application.rank_airports import assess_coverage, rank_airports
from airport_intel.domain.airport import NEW_ENGLAND, Airport
from airport_intel.domain.errors import PeriodNotCovered
from airport_intel.domain.metrics import DelayTotals

SID = "00000000-0000-0000-0000-000000000001"
# Two airports per state, ids 1..12; passengers grow with the id so the ranking order is known.
AIRPORTS = [Airport(i * 2 + k + 1, f"{s}{k}", f"{s} airport {k}", "City", s)
            for i, s in enumerate(NEW_ENGLAND) for k in range(2)]


def _year(key: str, y: int) -> dict:
    return {"key": f"{key}-{y}", "first": f"{y}-01-01", "last": f"{y}-12-01"}


class FakeRepo:
    facts: dict = {}

    def __init__(self, t100_states, ontime=True, taf_years=(2025, 2030)):
        parts = [_year(s, y) for s in t100_states for y in (2024, 2025)]
        self.ontime = ontime
        self.manifest = {"sources": {"BTS_T100": {"partitions": parts},
                                     "FAA_TAF": {"partitions": [{"key": "2025", "first": None, "last": None}]}}}
        self.taf_years = taf_years
        self.loaded = set(t100_states)

    def snapshot_status(self, snapshot_id=None):
        return {"snapshot_id": SID, "coverage": self.manifest}

    def covered_months(self, snapshot_id, source, airport_id, start, end):
        assert source == "BTS_ONTIME"  # T-100 is checked against the manifest
        return 12 if self.ontime else 11

    def list_airports(self, search=None, region=None):
        return AIRPORTS

    def monthly_traffic(self, snapshot_id, ids, start, end):
        out = []
        for a in AIRPORTS:
            if a.airport_id in ids and a.state in self.loaded:
                pax = 100_000 + a.airport_id * 1_000 if start.year == 2025 else 100_000
                out.append(Traffic(a.airport_id, start, pax, int(pax / Decimal("0.85")), 1000, 1000, 1000, 0))
        return out

    def punctuality(self, snapshot_id, ids, start, end, movement):
        return {i: Punctuality(i, 900, 10, DelayTotals(880, 180, None, None)) for i in ids}

    def official_enplanements(self, snapshot_id, codes, years):
        return {(c, fy): 100_000 * (fy - 2020) for c in codes for fy in years if fy in self.taf_years}

    def verified_facts(self, code):
        return self.facts.get(code, [])

    def evidence(self, snapshot_id, source_id, state, start, end):
        return []


def test_only_connecticut_loaded_is_partial_and_names_missing_states():
    r = rank_airports(FakeRepo(["CT"]), snapshot_id=SID)
    assert r.status == "partial"
    assert {row["airport"] for row in r.table.rows} == {"CT0", "CT1"}
    missing = r.scope.parameters["missing_states"]
    for state in ("ME", "MA", "NH", "RI", "VT"):
        assert state in missing and state in r.summary
        assert any(state in note for note in r.limitations)
    assert "CT" not in missing
    assert "2024 and 2025" in r.scope.parameters["missing_state_years"]


def test_nothing_loaded_raises():
    with pytest.raises(PeriodNotCovered, match="no complete BTS T-100"):
        rank_airports(FakeRepo([]), snapshot_id=SID)


def test_all_states_loaded_keeps_ranking_unchanged():
    r = rank_airports(FakeRepo(NEW_ENGLAND), snapshot_id=SID)
    assert "missing_states" not in r.scope.parameters
    assert not any("coverage" in note.lower() for note in r.limitations)
    # Largest growth first: the highest ids.
    assert [row["airport"] for row in r.table.rows][:3] == ["VT1", "VT0", "RI1"]
    assert len(r.table.rows) == 12


def test_missing_forecast_year_leaves_indicator_empty_not_zero():
    r = rank_airports(FakeRepo(NEW_ENGLAND, taf_years=(2025,)), snapshot_id=SID)
    assert r.table.rows == []  # no airport has all four indicators
    assert len(r.sections[0].table.rows) == 12  # the two-indicator ranking still covers everyone
    assert all(row["forecast"] is None for row in r.sections[0].table.rows)
    assert r.scope.parameters["missing_forecast_years"] == "2030"


def test_partial_ontime_year_drops_delay_indicator():
    r = rank_airports(FakeRepo(NEW_ENGLAND, ontime=False), snapshot_id=SID)
    assert r.table.rows == [] and r.scope.parameters["incomplete_ontime_year"] == 2025
    assert any("On-Time" in note for note in r.limitations)


def test_assess_coverage_flags_a_single_missing_year():
    manifest = {"BTS_T100": [_year("CT", 2024), _year("CT", 2025), _year("MA", 2025)]}
    cov = assess_coverage(manifest, ("CT", "MA"), 2025)
    assert cov.missing == {"MA": [2024]} and cov.covered_states == ("CT",)


def test_the_summary_says_what_put_the_leader_first():
    r = rank_airports(FakeRepo(NEW_ENGLAND), snapshot_id=SID)
    row = r.table.rows[0]
    assert f"{row['airport']} ranks first because of these points: " in r.summary
    assert f"passenger growth {row['points_growth']:.1f} of 25" in r.summary
