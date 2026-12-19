"""Structured query tables: the allowlist, checks, wording and the SQL they compile to."""
import locale
from datetime import date
from decimal import Decimal
from typing import get_args
from uuid import UUID

import pytest
from pydantic import ValidationError

from airport_intel.application import query as q
from airport_intel.application.periods import _covers, month_label
from airport_intel.application.query import SUBJECTS, QueryChoice, QuerySpec, query_table, states_of
from airport_intel.domain.airport import REGIONS, STATE_NAMES, Airport
from airport_intel.domain.answer import ToolResult
from airport_intel.domain.contracts import Evidence
from airport_intel.domain.errors import AnalysisError, UnknownAirport
from airport_intel.infrastructure.database.query_compiler import compile_query

SID = UUID(int=1)
START, END = date(2025, 1, 1), date(2026, 1, 1)
AIRPORTS = [Airport(1, "SFO", "San Francisco International", "San Francisco", "CA"),
            Airport(2, "LAX", "Los Angeles International", "Los Angeles", "CA"),
            Airport(3, "ANC", "Ted Stevens Anchorage International", "Anchorage", "AK")]


class FakeRepo:
    def __init__(self, rows=(), airports=AIRPORTS):
        self.rows, self.airports, self.specs, self.checked = list(rows), airports, [], []

    def list_airports(self, search=None, region=None):
        return self.airports

    def covered_months(self, snapshot_id, source_id, airport_id, start, end):
        self.checked.append(airport_id)
        return 12

    def evidence(self, snapshot_id, source_id, state, start, end):
        return [Evidence(id=f"{source_id}:{state}", source_id=source_id, title="t", source_url="u",
                         dataset_version="v", retrieved_at="2026-01-01", locator="l")]

    def run_query(self, snapshot_id, spec):
        self.specs.append(spec)
        return self.rows


def choice(subject="traffic", dimensions=("airport",), metrics=("passengers",), **kw):
    return QueryChoice(subject=subject, dimensions=list(dimensions), metrics=list(metrics), **kw)


def spec(c=None, airports=(), states=("CA",)):
    return QuerySpec(choice=c or choice(), airports=airports, states=states, start=START, end_exclusive=END)


def table(repo, c=None, airports=(), region=None) -> ToolResult:
    return query_table(repo, snapshot_id=SID, choice=c or choice(), airport_codes=list(airports), region=region,
                       start=START, end_exclusive=END)


def test_registry_is_consistent():
    assert set(get_args(q.Subject)) == set(SUBJECTS)
    assert set(get_args(q.Dimension)) == set(q.DIMENSION_LABELS) == {d for s in SUBJECTS.values()
                                                                    for d in s.dimensions}
    assert set(get_args(q.Metric)) == {m for s in SUBJECTS.values() for m in s.metrics}
    for subject in SUBJECTS.values():
        for m in subject.metrics.values():
            assert (m.basis is None) == (m.denominator is None)
            if m.basis:  # the count shown is the count divided by
                basis = subject.metrics[m.basis]
                assert basis.kind == "count" and basis.numerator == m.denominator


@pytest.mark.parametrize("metrics,expected", [
    (["delay_rate"], ["delay_rate", "eligible_flights"]),
    (["average_delay"], ["average_delay", "eligible_flights"]),
    (["cancellation_rate"], ["cancellation_rate", "flights"]),
    (["delay_rate", "cancellation_rate"], ["delay_rate", "cancellation_rate", "eligible_flights", "flights"]),
])
def test_ratios_bring_their_own_count(metrics, expected):
    assert spec(choice("delays", metrics=metrics)).columns == expected


def test_summary_gives_the_count_behind_a_rate():
    repo = FakeRepo([{"airport": "SFO", "delay_rate": 0.4, "eligible_flights": 5}])
    r = table(repo, choice("delays", metrics=["delay_rate"]))
    assert r.summary.endswith("The first row is SFO: share delayed 15+ min 40.0% (based on 5 eligible flights).")
    assert [c.key for c in r.table.columns] == ["airport", "delay_rate", "eligible_flights"]


@pytest.mark.parametrize("value,count,text", [
    (None, 0, "not available (based on 0 eligible flights)"), (1.0, 1, "100.0% (based on 1 eligible flight)"),
    (None, None, "not available (number of eligible flights not available)")])
def test_summary_with_missing_or_single_counts(value, count, text):
    r = table(FakeRepo([{"airport": "SFO", "delay_rate": value, "eligible_flights": count}]),
              choice("delays", metrics=["delay_rate"]))
    assert text in r.summary


def test_empty_result_reads_well():
    r = table(FakeRepo(), choice("delays", metrics=["flights"]), region="California")
    assert r.summary == "No rows were reported for delays and cancellations (California) in 2025."
    assert r.status == "insufficient_data" and r.chart is None


def test_truncation_is_in_the_summary():
    rows = [{"airport": c, "passengers": n} for c, n in (("LAX", 3), ("SFO", 2), ("ANC", 1))]
    r = table(FakeRepo(rows), choice(limit=2))
    assert "showing the first 2 rows (more match)" in r.summary and len(r.table.rows) == 2
    assert any("more rows match" in x for x in r.limitations)
    assert "more match" not in table(FakeRepo(rows), choice(limit=3)).summary


def test_first_row_label():
    def first(v):
        return table(FakeRepo([{"destination": v, "passengers": 1}]), choice("routes", ["destination"])).summary
    assert "The first row is not reported:" in first(None) and "The first row is not reported:" in first("")
    assert "The first row is 0:" in first(0)


def test_states_of():
    assert states_of(None, ["ca ", "AK", "CA"]) == ["AK", "CA"]
    assert states_of("california", ["CA"]) == states_of(" ca ", ["ca"]) == ["CA"]
    assert states_of("new england", list(STATE_NAMES)) == list(REGIONS["New England"])


@pytest.mark.parametrize("region", [None, " ", "California"])
def test_states_of_without_data(region):
    with pytest.raises(AnalysisError, match="^No data is currently loaded.$"):
        states_of(region, [])


def test_unavailable_region_is_not_advertised():
    with pytest.raises(AnalysisError) as e:
        states_of("New England", ["CA", "AK"])
    assert str(e.value) == "No data is loaded for 'New England'. Available: Alaska, California."


def test_partly_loaded_region_names_the_missing_states():
    with pytest.raises(AnalysisError) as e:
        states_of("New England", ["CT", "MA", "NH", "RI"])
    assert "only partly loaded: there is no data for Maine, Vermont." in str(e.value)
    assert "No data is loaded" not in str(e.value)


def test_airport_codes_are_normalized_and_deduplicated():
    repo = FakeRepo([{"airport": "SFO", "passengers": 1}])
    r = table(repo, airports=[" sfo", "LAX", "SFO"] * 4)  # 12 spellings of 2 airports
    assert repo.specs[0].airports == ("SFO", "LAX") and r.scope.airports == ["SFO", "LAX"]


@pytest.mark.parametrize("codes,error,message", [
    (["SFO", "xxx", "YYY"], UnknownAirport, "Airports 'XXX', 'YYY' are not in the loaded data."),
    (["xxx"], UnknownAirport, "Airport 'XXX' is not in the loaded data."),
    (["SFO", "  "], AnalysisError, "An airport code is blank."),
    ([f"A{i:02}" for i in range(11)], AnalysisError, "A table covers at most 10 named airports; 11 were given."),
])
def test_airport_code_errors(codes, error, message):
    with pytest.raises(error) as e:
        table(FakeRepo(), airports=codes)
    assert str(e.value) == message


def test_airports_and_region_together_are_refused():
    with pytest.raises(AnalysisError, match="not both"):
        table(FakeRepo(), airports=["SFO"], region="California")
    table(FakeRepo(), airports=["SFO"], region=" ")  # blank is no region


@pytest.mark.parametrize("c", [
    choice("delays", metrics=["flights"], service="all_reported"), choice(movement="arrival"),
    choice("routes", movement="arrival"), choice("traffic", ["destination"]), choice("delays"),
    choice(sort_by="month"), choice(sort_by="seats"), choice(metrics=["seats", "seats"]),
])
def test_choices_that_would_be_ignored_or_unknown_are_refused(c):
    repo = FakeRepo()
    with pytest.raises(AnalysisError, match="^This table cannot be built: "):
        table(repo, c)
    assert repo.specs == []


def test_default_parameters_may_be_spelled_out():
    table(FakeRepo(), choice("delays", metrics=["flights"], service="scheduled_pax", movement="arrival"))
    table(FakeRepo(), choice(movement="departure", service="all_reported"))


@pytest.mark.parametrize("limit", [0, 51])
def test_limit_bounds_are_advertised_and_explained(limit):
    with pytest.raises(AnalysisError, match="the limit must be between 1 and 50"):
        table(FakeRepo(), choice(limit=limit))
    schema = QueryChoice.model_json_schema()["properties"]["limit"]["anyOf"][0]
    assert (schema["type"], schema["minimum"], schema["maximum"]) == ("integer", 1, 50)


def test_default_limit_shows_every_month():
    rows = [{"month": date(2025, m, 1), "passengers": m} for m in range(1, 13)]
    r = table(FakeRepo(rows), choice(dimensions=["month"]))
    assert len(r.table.rows) == 12 and "more match" not in r.summary
    assert spec().limit == spec(choice(dimensions=["airport", "month"])).limit == 10
    assert spec(choice(dimensions=["month"], limit=3)).limit == 3
    decade = QuerySpec(choice=choice(dimensions=["month"]), states=("CA",), start=date(2015, 1, 1), end_exclusive=END)
    assert decade.limit == 50


@pytest.mark.parametrize("kw,kind", [({}, "line"), ({"sort_by": "month", "descending": False}, "line"),
                                     ({"sort_by": "month"}, "bar"), ({"sort_by": "passengers"}, "bar")])
def test_only_an_oldest_first_table_is_a_line(kw, kind):
    rows = [{"month": date(2025, m, 1), "passengers": m} for m in (1, 2)]
    assert table(FakeRepo(rows), choice(dimensions=["month"], **kw)).chart.type == kind


def test_query_id_is_canonical():
    month = choice(dimensions=["month"])
    same = [
        (spec(), spec(choice(sort_by="passengers"))),
        (spec(month), spec(choice(dimensions=["month"], descending=False))),
        (spec(month), spec(choice(dimensions=["month"], sort_by="month", descending=False))),
        (spec(airports=("SFO", "LAX")), spec(airports=("LAX", "SFO"))),
        (spec(states=("CA", "AK")), spec(states=("AK", "CA", "CA"))),
        (spec(), spec(choice(movement="departure"))), (spec(), spec(choice(limit=10))),
        (spec(month), spec(choice(dimensions=["month"], limit=12))),
    ]
    assert all(a.query_id == b.query_id for a, b in same)
    different = [spec(), spec(month), spec(choice(sort_by="passengers", descending=False)), spec(choice(limit=5)),
                 spec(choice(service="all_reported")), spec(airports=("SFO",)), spec(states=("AK",)),
                 spec(choice(metrics=["passengers", "seats"])),
                 spec(choice(metrics=["seats", "passengers"], sort_by="passengers")),
                 spec(choice(dimensions=["month"], sort_by="month"))]
    assert len({s.query_id for s in different}) == len(different)


def test_months_do_not_follow_the_locale(monkeypatch):
    assert [month_label(date(2025, m, 1)) for m in (1, 5, 9, 12)] == ["Jan 2025", "May 2025", "Sep 2025", "Dec 2025"]
    old = locale.setlocale(locale.LC_TIME)
    for name in ("de_DE.UTF-8", "fr_FR.UTF-8", "he_IL.UTF-8"):
        try:
            locale.setlocale(locale.LC_TIME, name)
        except locale.Error:
            continue
        try:
            assert month_label(date(2025, 5, 1)) == "May 2025"
        finally:
            locale.setlocale(locale.LC_TIME, old)
    r = table(FakeRepo([{"month": date(2025, 3, 1), "passengers": 1}]), choice(dimensions=["month"]))
    assert r.table.rows[0]["month"] == "Mar 2025"


@pytest.mark.parametrize("value,kind,text", [
    (Decimal("1234"), "count", "1,234"), (1234.0, "count", "1,234"), (1234, "count", "1,234"),
    (0.253, "percent", "25.3%"), (Decimal("0.0001"), "percent", "less than 0.1%"), (12.34, "number", "12.3"),
    (None, "count", "not available"), (float("nan"), "percent", "not available"),
    (float("inf"), "number", "not available"), (Decimal("NaN"), "count", "not available")])
def test_text(value, kind, text):
    assert q._text(value, kind) == text


def test_one_fixed_witness_per_state():
    repo, backwards = FakeRepo(), FakeRepo(airports=AIRPORTS[::-1])
    table(repo)
    table(backwards)
    assert repo.checked == backwards.checked == [3, 2]  # ANC for AK, then LAX for CA


def test_compiled_sql_binds_every_value():
    sql, params = compile_query(spec(choice("delays", ["month", "airport"], ["delay_rate"], movement="arrival",
                                            limit=7), airports=("SFO",)), SID)
    assert sql == (
        "SELECT month AS month, airport_code AS airport, "
        "sum(delayed)::numeric / nullif(sum(eligible), 0) AS delay_rate, sum(eligible) AS eligible_flights "
        "FROM analytics.delay_monthly WHERE snapshot_id = :snapshot_id AND month >= :start AND month < :end "
        "AND state = ANY(:states) AND airport_code = ANY(:airports) AND movement = :movement "
        "GROUP BY 1, 2 ORDER BY delay_rate DESC NULLS LAST, 1, 2 LIMIT :limit")
    assert params == {"snapshot_id": SID, "start": START, "end": END, "states": ["CA"], "airports": ["SFO"],
                      "movement": "arrival", "limit": 8}


def test_sorting_by_month_breaks_ties_on_the_other_dimension():
    sql, _ = compile_query(spec(choice(dimensions=["airport", "month"], sort_by="month")), SID)
    assert "ORDER BY month DESC NULLS LAST, 1 LIMIT" in sql


def test_names_outside_the_registry_never_reach_sql():
    with pytest.raises(ValidationError):
        choice(dimensions=["airport; DROP TABLE core.airport"])
    forged = QueryChoice.model_construct(subject="traffic", dimensions=["1; DROP TABLE x"], metrics=["passengers"],
                                         sort_by=None, descending=True, limit=10, service="scheduled_pax",
                                         movement="departure")
    with pytest.raises(KeyError):
        compile_query(QuerySpec.model_construct(choice=forged, airports=(), states=("CA",), start=START,
                                                end_exclusive=END), SID)


@pytest.mark.parametrize("partition,source,covered", [
    ({"key": "2025-01", "scope": "AK+CA"}, "BTS_ONTIME", True),
    ({"key": "2025-01", "scope": "VT"}, "BTS_ONTIME", False),
    ({"key": "2025-01"}, "BTS_ONTIME", True), ({"key": "CA-2025", "scope": ""}, "BTS_T100", True),
    ({"key": "AK-2025", "scope": ""}, "BTS_T100", False)])
def test_only_files_with_the_state_are_offered_as_available(partition, source, covered):
    assert _covers(partition, source, "CA") is covered
