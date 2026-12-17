from collections import defaultdict
from datetime import date
from uuid import UUID

import pytest

from airport_intel.application.long_haul import calculate_long_haul
from airport_intel.application.ports import ServiceDepartures
from airport_intel.domain.airport import Airport
from airport_intel.domain.contracts import Evidence
from airport_intel.domain.errors import AnalysisError, PeriodNotCovered, UnknownAirport

SID = UUID(int=1)
Y2025 = {"start": date(2025, 1, 1), "end_exclusive": date(2026, 1, 1)}


class FakeRepo:
    """Segments are (class, has seats, departures, distance); covers 2024 and 2025."""

    def __init__(self, *segments):
        self.segments = segments

    def get_airport(self, code):
        return Airport(1, "TST", "Test International", "Test", "AK") if code == "TST" else None

    def covered_months(self, snapshot_id, source_id, airport_id, start, end):
        months = {(y, m) for y in (2024, 2025) for m in range(1, 13)}
        return sum((start.year, start.month) <= x < (end.year, end.month) for x in months)

    def snapshot_status(self):
        parts = [{"key": f"{s}-{y}", "first": f"{y}-01-01", "last": f"{y}-12-01"}
                 for s, y in (("AK", 2025), ("AK", 2024), ("CA", 2019))]
        return {"snapshot_id": SID, "coverage": {"sources": {"BTS_T100": {"partitions": parts}}}}

    def departures_by_service(self, snapshot_id, airport_id, start, end, threshold):
        out = defaultdict(lambda: [0, 0, 0])
        for cls, seats, n, miles in self.segments:
            t = out[cls, seats]
            t[0] += n
            t[1] += n if miles is not None and miles >= threshold else 0
            t[2] += n if miles is None else 0
        return [ServiceDepartures(*k, *v) for k, v in out.items()]

    def evidence(self, *args):
        return [Evidence(id="BTS_T100:AK-2025", source_id="BTS_T100", title="t", source_url="https://x",
                         dataset_version="v", retrieved_at="now", locator="l")]


def run(*segments, **kw):
    args = {"snapshot_id": SID, "airport_code": "TST", **Y2025, **kw}
    return calculate_long_haul(FakeRepo(*segments), **args)


def shares(result):
    return {m.metric_id.removeprefix("long_haul_share_"): m.value and float(m.value) for m in result.metrics}


@pytest.mark.parametrize("miles, share", [(2999, 0), (3000, 1), (3001, 1)])
def test_threshold_is_inclusive(miles, share):
    assert shares(run(("F", True, 4, miles)))["scheduled_pax"] == share


def test_weighted_by_departures_not_routes():
    # One of two routes is long-haul (50% of routes) but only 1 of 100 departures.
    assert shares(run(("F", True, 99, 500), ("F", True, 1, 4000)))["scheduled_pax"] == 0.01


def test_populations():
    r = run(("F", True, 10, 4000), ("F", False, 10, 100), ("L", True, 10, 100), ("L", False, 10, 100),
            ("G", False, 30, 100), ("G", True, 10, 4000), ("P", False, 20, 4000))
    assert shares(r) == {"scheduled_pax": 1, "scheduled_cargo": 0.25, "pax_and_charter": 0.5,
                         "all_reported": 0.4}
    assert [row["departures"] for row in r.table.rows] == [10, 40, 20, 100]
    assert r.metrics[0].evidence_ids == ["BTS_T100:AK-2025"]
    assert r.status == "ok"


def test_unknown_distance_is_excluded_from_both_sides_and_disclosed():
    r = run(("F", True, 3, 100), ("F", True, 1, 4000), ("F", True, 6, None))
    assert (r.metrics[0].numerator, r.metrics[0].denominator) == (1, 4)
    assert r.table.rows[0]["unknown_distance"] == 6
    assert "6 departures" in r.limitations[0] and "6 departures" in r.metrics[0].caveats[0]
    assert r.status == "partial"


def test_missing_share_stays_null():
    r = run(("G", False, 2, 4000))
    assert shares(r)["scheduled_pax"] is None and r.table.rows[0]["share"] is None
    assert r.status == "partial"
    assert "no scheduled passenger departures" in r.summary and "100.0% for scheduled cargo" in r.summary


@pytest.mark.parametrize("segments", [(), (("F", True, 5, None),)])
def test_nothing_to_divide_by(segments):
    r = run(*segments)
    assert r.status == "insufficient_data" and set(shares(r).values()) == {None}
    assert "cannot be calculated" in r.summary


def test_sensitivity_columns():
    r = run(("F", True, 1, 2600), ("F", True, 1, 3200), ("F", True, 2, 5000), threshold_miles=4000)
    row = r.table.rows[0]
    assert (row["share"], row["share_2500"], row["share_3000"], row["share_3500"]) == (0.5, 1, 0.75, 0.5)
    assert {c.key for c in r.table.columns} == set(row)
    assert r.scope.parameters == {"threshold_miles": 4000} and "4,000" in r.assumptions[0]
    default = run(("F", True, 1, 2600))
    assert "share_3000" not in {c.key for c in default.table.columns}  # already the main share column


def test_summary_wording():
    r = run(("F", True, 9999, 100), ("F", True, 1, 4000), end_exclusive=date(2025, 7, 1))
    assert r.summary == (
        "From January 2025 to June 2025, less than 0.1% of scheduled passenger departures from Test "
        "International (TST) were long-haul, defined here as nonstop flights of 3,000 miles or more "
        "(1 of 10,000). The share was less than 0.1% for all reported flights, including cargo and charter; "
        "no scheduled cargo departures with a known distance were reported.")


def test_airport_code_is_normalized_and_unknown_one_rejected():
    assert run(airport_code=" tst ").scope.airports == ["TST"]
    with pytest.raises(UnknownAirport, match="XXX"):
        run(airport_code="XXX")


def test_uncovered_period_names_what_is_available():
    with pytest.raises(PeriodNotCovered, match=r"6 of the 12 months .* Available: 2024 to 2025\."):
        run(start=date(2025, 7, 1), end_exclusive=date(2026, 7, 1))


def test_partial_month_is_rejected():
    with pytest.raises(PeriodNotCovered, match="whole calendar months"):
        run(start=date(2025, 1, 15))


@pytest.mark.parametrize("kw", [{"threshold_miles": 0}, {"threshold_miles": 12_001},
                                {"end_exclusive": date(2025, 1, 1)}])
def test_invalid_input(kw):
    with pytest.raises(AnalysisError):
        run(**kw)


@pytest.mark.parametrize("miles", [1, 12_000])
def test_threshold_limits_are_allowed(miles):
    assert run(("F", True, 1, 12_000), threshold_miles=miles).metrics[0].value == 1
