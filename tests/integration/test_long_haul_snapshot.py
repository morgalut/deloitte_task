"""Repository and long-haul result on the real snapshot, against independently measured figures."""
from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine

from airport_intel.application.long_haul import calculate_long_haul
from airport_intel.config import Settings
from airport_intel.domain.airport import NEW_ENGLAND
from airport_intel.domain.errors import AnalysisError, PeriodNotCovered
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository

pytestmark = pytest.mark.snapshot
START, END = date(2025, 1, 1), date(2026, 1, 1)


@pytest.fixture(scope="module")
def repo(snapshot):
    engine = create_engine(Settings().database_url)
    yield PostgresAnalyticsRepository(engine)
    engine.dispose()


@pytest.fixture(scope="module")
def anc(repo, snapshot):
    return calculate_long_haul(repo, snapshot_id=UUID(snapshot), airport_code="ANC", start=START,
                               end_exclusive=END)


def test_anc_gold(anc):
    got = {m.metric_id: (int(m.denominator), int(m.numerator), round(float(m.value) * 100, 2))
           for m in anc.metrics}
    assert got == {"long_haul_share_scheduled_pax": (36053, 999, 2.77),
                   "long_haul_share_scheduled_cargo": (34786, 16744, 48.13),
                   "long_haul_share_pax_and_charter": (38163, 1061, 2.78),
                   "long_haul_share_all_reported": (88001, 27305, 31.03)}
    assert anc.status == "ok"


def test_anc_sensitivity_gold(anc):
    got = {r["service"]: (round(r["share_2500"] * 100, 2), round(r["share_3500"] * 100, 2))
           for r in anc.table.rows}
    assert got["All reported services"] == (43.15, 17.14)
    assert got["Scheduled passenger"] == (10.14, 0.23)
    assert got["Scheduled cargo"] == (60.91, 23.96)


def test_anc_summary_and_evidence(anc):
    for part in ("2.8%", "48.1%", "31.0%", "Ted Stevens Anchorage International (ANC)", "3,000 miles"):
        assert part in anc.summary
    [e] = anc.evidence
    assert e.id == "BTS_T100:AK-2025" and len(e.dataset_version) == 12
    assert e.source_url.startswith("https://www.transtats.bts.gov/")


def test_uncovered_period(repo, snapshot):
    with pytest.raises(PeriodNotCovered, match="0 of the 12 months in 2026.*Available: 2024 to 2025"):
        calculate_long_haul(repo, snapshot_id=UUID(snapshot), airport_code="ANC", start=END,
                            end_exclusive=date(2027, 1, 1))


def test_covered_months(repo, snapshot):
    def months(source, code, start=START, end=END, sid=snapshot):
        return repo.covered_months(UUID(str(sid)), source, repo.get_airport(code).airport_id, start, end)

    assert months("BTS_T100", "ANC", date(2023, 7, 1), date(2025, 4, 1)) == 15
    assert months("BTS_T100", "OWK") == 12  # traffic in a single month, but the file covers the year
    assert months("BTS_ONTIME", "LAX") == 12
    assert (months("DATASF_PAX", "SFO"), months("DATASF_PAX", "LAX")) == (12, 0)
    assert months("BTS_T100", "ANC", sid=uuid4()) == 0


def test_other_snapshot_sees_nothing(repo):
    anc = repo.get_airport("anc")
    assert repo.departures_by_service(uuid4(), anc.airport_id, START, END, 3000) == []
    assert repo.evidence(uuid4(), "BTS_T100", "AK", START, END) == []


def test_evidence_per_partition(repo, snapshot):
    def ids(*args):
        return [e.id for e in repo.evidence(UUID(snapshot), *args)]

    assert ids("BTS_T100", "AK", date(2024, 6, 1), END) == ["BTS_T100:AK-2024", "BTS_T100:AK-2025"]
    assert ids("BTS_ONTIME", "CA", START, date(2025, 3, 1)) == ["BTS_ONTIME:2025-01", "BTS_ONTIME:2025-02"]
    assert ids("FAA_TAF", "MA", START, END) == ["FAA_TAF:2025"]


def test_airport_search(repo, snapshot):
    assert [a.code for a in repo.list_airports("ted stevens")] == ["ANC"]
    assert "BOS" in [a.code for a in repo.list_airports("bOsT", region="new england")]
    ne = repo.list_airports(region="New England")
    assert {a.state for a in ne} == set(NEW_ENGLAND) and [a.code for a in ne] == sorted(a.code for a in ne)
    assert repo.list_airports("%") == []
    assert repo.get_airport("ZZZ") is None
    assert str(repo.current_snapshot_id()) == str(repo.snapshot_status()["snapshot_id"]) == snapshot
    with pytest.raises(AnalysisError, match="New England"):
        repo.list_airports(region="Midwest")
