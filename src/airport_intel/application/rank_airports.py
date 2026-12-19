"""Screening of a region's airports by pressure signals (design 8.3, tier A).

A high score means growth, full planes and delays: reasons to look closer. It is not evidence that a terminal
expansion is feasible or profitable, which needs terminal capacity data that the loaded sources do not have.

The work is split into stages, each with one job:
  1. assess_coverage   which states and sources the snapshot manifest covers (pure, no queries)
  2. screen_airports   eligible airports and their four indicators (business rules)
  3. score             the two rankings and the rank ranges (policy)
  4. _project_sizes    what the fees of additional passengers could repay; never part of the score
  5. _build_result     tables, notes and evidence for the answer (presentation)
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from airport_intel.application.analytics.statistics import delay_record_coverage
from airport_intel.application.periods import cell, percent
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.application.results import dedupe, metric, name
from airport_intel.domain.airport import ALL_LOADED, PRIMARY_AIRPORT_ENPLANEMENTS, REGIONS, STATE_NAMES, Airport
from airport_intel.domain.answer import ChartSpec, Column, ScopeView, Section, Table, ToolResult
from airport_intel.domain.contracts import Evidence
from airport_intel.domain.errors import AnalysisError, InvalidQuery, PeriodNotCovered
from airport_intel.domain.investment import CASES, VERSION, Investment, Repayable, repayable
from airport_intel.domain.metrics import count, growth, ratio
from airport_intel.domain.scoring import SCREEN_V1, SCREEN_V1_REDUCED, Policy, rank

# Delay records cover only some airlines. Below this share of an airport's departures the delay rate
# says too little about the airport, so it gets no four-indicator score.
MIN_DELAY_COVERAGE = Decimal("0.5")
FORECAST_YEARS = 5
# A ranking of several states has dozens of airports; the tables list them all, the key figures only the first.
KEY_FIGURES = 16
FEE_LAW = Evidence(
    id="LAW:49USC40117", source_id="US_CODE", title="49 U.S. Code 40117, Passenger facility charges",
    source_url="https://www.law.cornell.edu/uscode/text/49/40117", dataset_version="text as published",
    retrieved_at="2026-12-19", locator="(b)(1) amount; (d) approval; (e)(2) passengers who do not pay")

Values = dict[int, dict[str, Decimal | None]]


def rank_airports(repo: AnalyticsRepository, *, snapshot_id: UUID, region: str = "New England",
                  year: int = 2025, investment: Investment | None = None) -> ToolResult:
    investment = investment or Investment()
    if problem := investment.problem():
        raise InvalidQuery(problem)
    region, states = resolve_region(region)
    coverage = assess_coverage(_manifest(repo, snapshot_id), states, year)
    if not coverage.covered_states:
        raise PeriodNotCovered(f"The loaded data has no complete BTS T-100 traffic for {year - 1} and {year} in "
                               f"any requested state ({', '.join(states)}), so no ranking of "
                               f"{_airports_of(region)} can be made.")
    airports = [a for a in repo.list_airports() if a.state in coverage.covered_states]
    if not airports:
        raise PeriodNotCovered(f"No airports with complete traffic coverage are loaded for {region}.")
    coverage = replace(coverage, ontime_complete=_ontime_complete(repo, snapshot_id, airports[0], year))
    screening = screen_airports(repo, snapshot_id, airports, year, use_delays=coverage.ontime_complete)
    if not screening.eligible:
        raise AnalysisError(f"None of the {_airports_of(region)} had {PRIMARY_AIRPORT_ENPLANEMENTS:,} departing "
                            f"passengers in {year}.")
    return _build_result(repo, snapshot_id, region, year, coverage, screening, score(screening.values),
                         investment)


# 1. Coverage ---------------------------------------------------------------------------------------------

# The whole country is answered with what is loaded, and the answer says that this is not the whole country.
EVERYWHERE = {ALL_LOADED, "all", "all states", "everywhere", "us", "usa", "u.s.", "united states", "the united states"}


def resolve_region(region: str) -> tuple[str, tuple[str, ...]]:
    key = region.strip().lower()
    for known, states in REGIONS.items():
        if known.lower() == key:
            return known, states
    if key in EVERYWHERE:
        return ALL_LOADED, tuple(STATE_NAMES)
    for code, label in STATE_NAMES.items():
        if key in (code.lower(), label.lower()):
            return label, (code,)
    raise AnalysisError(f"Rankings are available for {', '.join([*REGIONS, *STATE_NAMES.values()])} or {ALL_LOADED}.")


def _airports_of(region: str) -> str:
    return "airports in the loaded states" if region == ALL_LOADED else f"{region} airports"


@dataclass(frozen=True)
class Coverage:
    states: tuple[str, ...]
    missing: dict[str, list[int]]  # state -> years without a complete T-100 file ("CT-2025")
    ontime_complete: bool = False  # On-Time files are national: the whole ranking year or nothing

    @property
    def covered_states(self) -> tuple[str, ...]:
        return tuple(s for s in self.states if s not in self.missing)

    def gap_text(self) -> str:
        return ", ".join(f"{s} ({' and '.join(map(str, ys))})" for s, ys in self.missing.items())


def assess_coverage(manifest: dict[str, list[dict]], states: tuple[str, ...], year: int) -> Coverage:
    """Every state must have whole T-100 years for the ranking year and the one before, otherwise growth
    is not comparable. A state without them is named, never silently dropped from a regional ranking."""
    t100 = manifest.get("BTS_T100", [])
    missing: dict[str, list[int]] = {}
    for state in states:
        months = _months([p for p in t100 if p["key"].startswith(f"{state}-")])
        gaps = [y for y in (year - 1, year) if not _whole_year(months, y)]
        if gaps:
            missing[state] = gaps
    return Coverage(states, missing)


def _ontime_complete(repo: AnalyticsRepository, snapshot_id: UUID, airport: Airport, year: int) -> bool:
    """On-Time files are national, so any airport tells whether the whole year is in the snapshot."""
    return repo.covered_months(snapshot_id, "BTS_ONTIME", airport.airport_id, date(year, 1, 1),
                               date(year + 1, 1, 1)) >= 12


def _manifest(repo: AnalyticsRepository, snapshot_id: UUID) -> dict[str, list[dict]]:
    status = repo.snapshot_status(snapshot_id) or {}
    sources = (status.get("coverage") or {}).get("sources", {})
    return {source: s.get("partitions", []) for source, s in sources.items()}


def _months(partitions: list[dict]) -> set[int]:
    out: set[int] = set()
    for p in partitions:
        if p.get("first") and p.get("last"):
            first, last = date.fromisoformat(p["first"]), date.fromisoformat(p["last"])
            out.update(range(first.year * 12 + first.month, last.year * 12 + last.month + 1))
    return out


def _whole_year(months: set[int], year: int) -> bool:
    return set(range(year * 12 + 1, year * 12 + 13)) <= months


# 2. Screening --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Screening:
    eligible: list[Airport]
    small: list[tuple[Airport, int]]  # below the passenger floor, largest first
    values: Values
    passengers: dict[int, int]
    delay_coverage: dict[int, Decimal]
    missing_forecast_years: list[int] = field(default_factory=list)


def screen_airports(repo: AnalyticsRepository, snapshot_id: UUID, airports: list[Airport], year: int, *,
                    use_delays: bool) -> Screening:
    start, end, prior = date(year, 1, 1), date(year + 1, 1, 1), date(year - 1, 1, 1)
    ids = [a.airport_id for a in airports]
    now, before = _yearly(repo, snapshot_id, ids, start, end), _yearly(repo, snapshot_id, ids, prior, start)
    passengers = {a.airport_id: now.get(a.airport_id, {}).get("passengers", 0) for a in airports}
    eligible = [a for a in airports if passengers[a.airport_id] >= PRIMARY_AIRPORT_ENPLANEMENTS]
    small = sorted(((a, passengers[a.airport_id]) for a in airports
                    if 0 < passengers[a.airport_id] < PRIMARY_AIRPORT_ENPLANEMENTS), key=lambda x: -x[1])
    if not eligible:
        return Screening([], small, {}, passengers, {})

    eligible_ids = [a.airport_id for a in eligible]
    # A partial On-Time year would give a biased delay rate: without the full year there is no delay indicator.
    delays = repo.punctuality(snapshot_id, eligible_ids, start, end, "departure") if use_delays else {}
    years = [year, year + FORECAST_YEARS]
    forecast = repo.official_enplanements(snapshot_id, [a.code for a in eligible], years)
    # A fiscal year absent from the loaded TAF leaves the forecast indicator empty (None), never zero.
    missing_fy = [fy for fy in years if not any(k[1] == fy for k in forecast)]

    values: Values = {}
    delay_coverage: dict[int, Decimal] = {}
    for a in eligible:
        n, p = now[a.airport_id], before.get(a.airport_id, {})
        d = delays.get(a.airport_id)
        cov = (delay_record_coverage(d.reported, d.cancelled, n["performed"]) if d else None) or Decimal(0)
        f0, f5 = forecast.get((a.code, year)), forecast.get((a.code, year + FORECAST_YEARS))
        values[a.airport_id] = {
            "growth": growth("passenger_growth", n["passengers"], p.get("passengers")).value,
            "occupancy": ratio("seat_occupancy", n["passengers"], n["seats"]).value,
            "forecast": (Decimal(f5) / Decimal(f0)) ** (Decimal(1) / FORECAST_YEARS) - 1 if f0 and f5 else None,
            "delay": (ratio("departure_delay_rate", d.delays.delayed, d.delays.eligible).value
                      if d and cov >= MIN_DELAY_COVERAGE else None),
        }
        delay_coverage[a.airport_id] = cov
    return Screening(eligible, small, values, passengers, delay_coverage, missing_fy)


# 3. Scoring ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Ranking:
    full: list[tuple[int, Decimal]]  # four indicators; airports missing one are left out
    reduced: list[tuple[int, Decimal]]  # growth and seats filled only
    spread: dict[int, str]  # rank range of the full ranking


def score(values: Values) -> Ranking:
    return Ranking(rank(SCREEN_V1, values), rank(SCREEN_V1_REDUCED, values), _rank_range(SCREEN_V1, values))


# 4. Project size ------------------------------------------------------------------------------------------

def _project_sizes(repo: AnalyticsRepository, snapshot_id: UUID, eligible: list[Airport], year: int,
                   inputs: Investment) -> dict[int, Repayable | None]:
    years = list(range(year, year + inputs.years + 1))
    by_code: dict[str, dict[int, int]] = {}
    for (code, fy), n in repo.official_enplanements(snapshot_id, [a.code for a in eligible], years).items():
        by_code.setdefault(code, {})[fy] = n
    return {a.airport_id: repayable(by_code.get(a.code, {}), year, inputs) for a in eligible}


def _capped(repo: AnalyticsRepository, a: Airport, year: int) -> bool:
    """A verified legal passenger cap is in force after the base year, so the forecast growth may not be allowed."""
    return any(f.metric_id == "annual_passenger_cap" and (f.valid_to is None or f.valid_to.year > year)
               for f in repo.verified_facts(a.code))


def _project_section(repo: AnalyticsRepository, eligible: list[Airport], sizes: dict[int, Repayable | None],
                     year: int, inputs: Investment) -> Section:
    def row(a: Airport) -> dict:
        r = sizes[a.airport_id]
        return {"airport": a.code, "name": a.name, "extra": round(r.extra_passengers) if r else None,
                **{case: round(r.amounts[case]) if r else None for case in CASES},
                "per_passenger": round(float(r.per_passenger), 2) if r and r.per_passenger is not None else None,
                "cap": "Legal passenger cap" if _capped(repo, a, year) else "None verified"}

    rows = sorted(map(row, eligible), key=lambda r: (r["middle"] is None, -(r["middle"] or 0), r["airport"]))
    return Section(
        title="Project size that extra passenger fees could repay",
        note=f"A scenario, not profit, and not part of the score. Fees of ${inputs.fee_usd:.2f} from passengers added "
             f"after {year} under the FAA forecast, over {inputs.years} years at {inputs.interest_percent:g}% "
             f"interest. The middle case uses {inputs.growth_percent:g}% of the forecast growth; low and high use "
             "half and one and a half times that. Larger airports lead because they have more passengers; the "
             "amount per current passenger removes size.",
        table=Table(rows=rows, columns=[
            Column(key="airport", label="Airport", kind="text"), Column(key="name", label="Name", kind="text"),
            Column(key="extra", label=f"Extra passengers in {year + inputs.years}", kind="count"),
            Column(key="low", label="Low case, US$", kind="count"),
            Column(key="middle", label="Middle case, US$", kind="count"),
            Column(key="high", label="High case, US$", kind="count"),
            Column(key="per_passenger", label="Middle case per current passenger, US$", kind="number"),
            Column(key="cap", label="Legal limit on growth", kind="text")]))


def _usd(v: Decimal) -> str:
    if v >= 1_000_000_000:
        return f"${v / 1_000_000_000:.1f} billion"
    if v >= 100_000:
        return f"${v / 1_000_000:.1f} million"
    return "less than $0.1 million" if v else "$0"


def _why_first(row: dict) -> str:
    """Where the leader's points come from, largest first."""
    parts = sorted(SCREEN_V1.indicators, key=lambda i: row[f"points_{i.key}"], reverse=True)
    listed = ", ".join(f"{i.label.lower().replace('faa', 'FAA')} {row[f'points_{i.key}']:.1f} of {i.weight * 100:.0f}"
                       for i in parts)
    return f" {row['airport']} ranks first because of these points: {listed}."


def _project_summary(top: list[Airport], eligible: list[Airport], sizes: dict[int, Repayable | None],
                     inputs: Investment) -> str:
    known = [f"{_usd(r.amounts['middle'])} at {a.code}" for a in top if (r := sizes[a.airport_id])]
    if not known:
        return ""
    most, largest = max(((r.amounts["middle"], a) for a in eligible if (r := sizes[a.airport_id])),
                        key=lambda x: x[0])
    lead = "" if largest in top or not most else f" The largest amount was {_usd(most)} at {name(largest)}."
    return (f" If the passengers the FAA expects to be added each paid a ${inputs.fee_usd:.2f} airport fee, "
            f"{inputs.years} years of those fees could repay a project of about {', '.join(known)}.{lead} This "
            "is a scenario, not profit.")


# 5. Presentation -----------------------------------------------------------------------------------------

def _coverage_notes(region: str, year: int, coverage: Coverage, screening: Screening) -> list[str]:
    notes = []
    if coverage.missing:
        which = "that state" if len(coverage.missing) == 1 else "those states"
        notes.append(f"Incomplete regional coverage: BTS T-100 traffic is not loaded for {coverage.gap_text()}. "
                     f"Airports in {which} are not in this ranking, so it covers only part of the region.")
    if not coverage.ontime_complete:
        notes.append(f"BTS On-Time data does not cover all of {year}, so no airport has a delay indicator "
                     "and none gets a four-indicator score.")
    if screening.missing_forecast_years:
        notes.append("The loaded FAA Terminal Area Forecast has no enplanements for fiscal year "
                     f"{' or '.join(map(str, screening.missing_forecast_years))}, so the forecast indicator is "
                     "unavailable (not counted as zero).")
    return notes


def _parameters(region: str, coverage: Coverage, screening: Screening, year: int, inputs: Investment) -> dict:
    out: dict = {"region": region, **inputs.model_dump(), "project_size_method": VERSION,
                 "policy": SCREEN_V1.version, "min_passengers": PRIMARY_AIRPORT_ENPLANEMENTS}
    if coverage.missing:
        out["missing_states"] = ", ".join(coverage.missing)
        out["missing_state_years"] = coverage.gap_text()
    if not coverage.ontime_complete:
        out["incomplete_ontime_year"] = year
    if screening.missing_forecast_years:
        out["missing_forecast_years"] = ", ".join(map(str, screening.missing_forecast_years))
    return out


def _evidence(repo: AnalyticsRepository, snapshot_id: UUID, year: int, coverage: Coverage) -> list:
    start, end, prior = date(year, 1, 1), date(year + 1, 1, 1), date(year - 1, 1, 1)
    any_state = coverage.states[0]
    out = [e for st in coverage.covered_states for e in repo.evidence(snapshot_id, "BTS_T100", st, prior, end)]
    if coverage.ontime_complete:
        out += repo.evidence(snapshot_id, "BTS_ONTIME", any_state, start, end)
    out += repo.evidence(snapshot_id, "FAA_TAF", any_state, start, end)
    return dedupe(out)


def _build_result(repo: AnalyticsRepository, snapshot_id: UUID, region: str, year: int, coverage: Coverage,
                  screening: Screening, ranking: Ranking, investment: Investment) -> ToolResult:
    eligible, values = screening.eligible, screening.values
    full, reduced = ranking.full, ranking.reduced
    by_id = {a.airport_id: a for a in eligible}
    info = {aid: {"passengers": screening.passengers[aid], "coverage": screening.delay_coverage[aid]}
            for aid in by_id}

    main_rows = [_row(i + 1, by_id[aid], s, values[aid], SCREEN_V1, info[aid]) | {"rank_range": ranking.spread[aid]}
                 for i, (aid, s) in enumerate(full)]
    reduced_rows = [_row(i + 1, by_id[aid], s, values[aid], SCREEN_V1_REDUCED, info[aid])
                    for i, (aid, s) in enumerate(reduced)]
    unscored = [{"airport": a.code, "name": a.name, "passengers": info[a.airport_id]["passengers"],
                 "reason": _missing(values[a.airport_id], info[a.airport_id]["coverage"])}
                for a in eligible if a.airport_id not in dict(full)]
    unscored += [{"airport": a.code, "name": a.name, "passengers": n,
                  "reason": f"Fewer than {PRIMARY_AIRPORT_ENPLANEMENTS:,} departing passengers"}
                 for a, n in screening.small]

    top = [by_id[aid] for aid, _ in full[:3]]
    metrics = [metric(count("airports_screened", len(eligible), "airports"), "Airports screened")]
    metrics += [metric(count("screen_score", s, "points"), f"Screening score, {by_id[aid].code}",
                       f"screen_score_{by_id[aid].code}") for aid, s in full[:KEY_FIGURES]]
    metrics += [metric(count("screen_score_reduced", s, "points"), f"Two-indicator score, {by_id[aid].code}",
                       f"screen_score_reduced_{by_id[aid].code}") for aid, s in reduced[:KEY_FIGURES]]
    sizes = _project_sizes(repo, snapshot_id, eligible, year, investment)
    for a in top:
        if r := sizes[a.airport_id]:
            m = count("fee_funded_project", round(r.amounts["middle"]), "US dollars",
                      caveats=["Scenario: fees of forecast extra passengers only, not profit."])
            metrics.append(metric(m.model_copy(update={"state": "scenario"}),
                                  f"Project size fees could repay, {a.code}",
                                  f"fee_funded_project_{a.code}"))

    summary = _summary(region, year, len(eligible), full, reduced, by_id, top)
    if main_rows:
        summary += _why_first(main_rows[0])
    summary += _project_summary(top, eligible, sizes, investment)
    if region == ALL_LOADED:
        summary = (f"This covers the {len(coverage.states)} loaded states ({', '.join(coverage.states)}), not the "
                   "whole United States. ") + summary
    if coverage.missing:
        summary = (f"Coverage is incomplete: no BTS T-100 traffic is loaded for {coverage.gap_text()}, so only "
                   f"{', '.join(coverage.covered_states)} airports are ranked. " + summary)

    what = _airports_of(region)
    return ToolResult(
        tool="rank", status="partial", title=f"{what[0].upper()}{what[1:]}: pressure screening, {year}",
        summary=summary,
        scope=ScopeView(airports=[a.code for a in eligible], start=date(year, 1, 1),
                        end_exclusive=date(year + 1, 1, 1), direction="outbound",
                        service="Scheduled passenger service", 
                        parameters=_parameters(region, coverage, screening, year, investment)),
        metrics=metrics,
        table=_table(main_rows, SCREEN_V1, with_range=True),
        chart=ChartSpec(type="bar", title="Screening score (0 to 100)", x="airport", y=["score"], kind="number"),
        sections=[
            Section(title="Two-indicator ranking of every eligible airport",
                    note=f"Policy {SCREEN_V1_REDUCED.version}: passenger growth and seats filled, 50% each. "
                         "A separate ranking: its scores cannot be compared with the table above.",
                    table=_table(reduced_rows, SCREEN_V1_REDUCED)),
            Section(title="Airports without a four-indicator score",
                    table=Table(rows=unscored, columns=[
                        Column(key="airport", label="Airport", kind="text"),
                        Column(key="name", label="Name", kind="text"),
                        Column(key="passengers", label=f"Departing passengers {year}", kind="count"),
                        Column(key="reason", label="Reason", kind="text")])),
            _project_section(repo, eligible, sizes, year, investment),
            Section(title="Expansion feasibility",
                    note="Insufficient data for every airport. Judging whether a terminal expansion would add "
                         "useful capacity needs peak-hour terminal capacity, gate and runway limits, approved "
                         "projects and costs. None of these is in the loaded public sources.",
                    table=Table(rows=[{"airport": a.code, "status": "Insufficient data",
                                       "next": "Terminal capacity study or airport master plan"} for a in top],
                                columns=[Column(key="airport", label="Airport", kind="text"),
                                         Column(key="status", label="Feasibility", kind="text"),
                                         Column(key="next", label="What to obtain next", kind="text")])),
        ],
        assumptions=[
            f"Airports qualify with at least {PRIMARY_AIRPORT_ENPLANEMENTS:,} departing passengers on scheduled "
            f"flights in {year}, the FAA's threshold for a primary airport.",
            f"Policy {SCREEN_V1.version}: four indicators weighted 25% each, each scaled to 0-100 between fixed "
            "bounds: passenger growth 0% to 15%, seats filled 70% to 95%, FAA forecast growth 0% to 6% a year, "
            "departures delayed 10% to 35%. These are engineering assumptions, not industry standards.",
            f"A delay rate is used only when delay records cover at least {percent(MIN_DELAY_COVERAGE)} of the "
            "airport's departures. Missing indicators are never treated as zero; the airport is left out "
            "instead.",
            f"The FAA forecast uses fiscal years (October to September), {year} to {year + FORECAST_YEARS}.",
            "Rank range: best and worst rank when each indicator in turn gets double weight.",
            f"Project size: the fee, {investment.years} years, the interest rate and the share of growth are "
            "assumptions you can change. All extra passengers are taken to depend on the project.",
        ],
        limitations=[
            *_coverage_notes(region, year, coverage, screening),
            "A high score is a reason to investigate, not a finding that expansion is needed or profitable.",
            "No source here measures terminal capacity, so terminal congestion cannot be confirmed.",
            "Growth of a small airport can reflect a single new route.",
            "The fee-funded project size is an upper estimate. By law the fee needs federal approval, may only pay "
            "for approved projects, and is not charged to everyone: free award tickets, more than two boardings on "
            "a one-way trip and small aircraft in Alaska are exempt. Fees may already be committed to older projects.",
            "Construction cost, rent, parking and shop income are not in the loaded sources, so profit cannot be "
            "calculated.",
            *([f"This ranking covers only the loaded states ({', '.join(coverage.states)}), not the whole United "
               "States."] if region == ALL_LOADED else []),
        ],
        evidence=[*_evidence(repo, snapshot_id, year, coverage), FEE_LAW])


def _yearly(repo, snapshot_id, ids, start, end) -> dict[int, dict[str, int]]:
    out: dict[int, dict[str, int]] = {}
    for t in repo.monthly_traffic(snapshot_id, ids, start, end):
        s = out.setdefault(t.airport_id, {"passengers": 0, "seats": 0, "performed": 0})
        s["passengers"] += t.passengers
        s["seats"] += t.seats
        s["performed"] += t.performed
    return out


def _rank_range(policy: Policy, values) -> dict[int, str]:
    places: dict[int, list[int]] = {}
    for variant in [policy, *(policy.emphasising(i.key) for i in policy.indicators)]:
        for place, (aid, _) in enumerate(rank(variant, values), 1):
            places.setdefault(aid, []).append(place)
    return {aid: f"{min(p)}" if min(p) == max(p) else f"{min(p)}-{max(p)}" for aid, p in places.items()}


def _missing(v: dict, coverage: Decimal) -> str:
    reasons = []
    if v["delay"] is None:
        reasons.append(f"delay records cover {percent(coverage)} of departures" if coverage else "no delay records")
    if v["forecast"] is None:
        reasons.append("no FAA forecast")
    if v["growth"] is None:
        reasons.append("no traffic in the previous year")
    return "; ".join(reasons).capitalize()


def _row(place: int, a: Airport, score: Decimal, v: dict, policy: Policy, info: dict) -> dict:
    points = policy.contributions(v)
    return {"rank": place, "airport": a.code, "name": a.name, "score": round(float(score), 1),
            "passengers": info["passengers"], **{k: cell(v[k]) for k in ("growth", "occupancy", "forecast", "delay")},
            **{f"points_{k}": round(float(p), 1) for k, p in points.items()}}


def _table(rows: list[dict], policy: Policy, with_range: bool = False) -> Table:
    cols = [Column(key="rank", label="Rank", kind="count"), Column(key="airport", label="Airport", kind="text"),
            Column(key="name", label="Name", kind="text"), Column(key="score", label="Score", kind="number")]
    if with_range:
        cols.append(Column(key="rank_range", label="Rank range", kind="text"))
    cols += [Column(key="passengers", label="Departing passengers", kind="count"),
             Column(key="growth", label="Passenger growth", kind="percent"),
             Column(key="occupancy", label="Seats filled", kind="percent")]
    keys = {i.key for i in policy.indicators}
    if "forecast" in keys:
        cols.append(Column(key="forecast", label="FAA forecast growth per year", kind="percent"))
    if "delay" in keys:
        cols.append(Column(key="delay", label="Departures delayed 15+ min", kind="percent"))
    cols += [Column(key=f"points_{i.key}", label=f"Points: {i.label.lower()}", kind="number")
             for i in policy.indicators]
    return Table(columns=cols, rows=rows)


def _summary(region, year, screened, full, reduced, by_id, top) -> str:
    text = (f"Of {screened} {_airports_of(region)} with at least {PRIMARY_AIRPORT_ENPLANEMENTS:,} departing passengers "
            f"in {year}, {len(full)} had all four screening indicators.")
    if top:
        lead = ", ".join(f"{name(a)} ({s:.1f})" for a, s in zip(top, [s for _, s in full[:3]], strict=False))
        text += f" The strongest pressure signals, with scores out of 100, were at {lead}."
    outside = [aid for aid, _ in reduced[:3] if aid not in dict(full)]
    if outside:
        text += (" On growth and seats filled alone, " + ", ".join(name(by_id[aid]) for aid in outside)
                 + (" also ranks among the top three, but lacks" if len(outside) == 1 else
                    " also rank among the top three, but lack") + " delay data for the full score.")
    return text + (" These scores flag pressure, not proven need: without terminal capacity data no airport can "
                   "be confirmed as an expansion candidate.")
