"""Screening of a region's airports by pressure signals (design 8.3, tier A).

A high score means growth, full planes and delays: reasons to look closer. It is not evidence that a terminal
expansion is feasible or profitable, which needs terminal capacity data that the loaded sources do not have.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

from airport_intel.application.periods import cell, check_months, percent
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.application.results import dedupe, metric, name
from airport_intel.domain.airport import PRIMARY_AIRPORT_ENPLANEMENTS, REGIONS, Airport
from airport_intel.domain.answer import ChartSpec, Column, ScopeView, Section, Table, ToolResult
from airport_intel.domain.errors import AnalysisError
from airport_intel.domain.metrics import count, growth, ratio
from airport_intel.domain.scoring import SCREEN_V1, SCREEN_V1_REDUCED, Policy, rank

# Delay records cover only some airlines. Below this share of an airport's departures the delay rate
# says too little about the airport, so it gets no four-indicator score.
MIN_DELAY_COVERAGE = Decimal("0.5")
FORECAST_YEARS = 5


def rank_airports(repo: AnalyticsRepository, *, snapshot_id: UUID, region: str = "New England",
                  year: int = 2025) -> ToolResult:
    states = {k.lower(): v for k, v in REGIONS.items()}.get(region.strip().lower())
    if states is None:
        raise AnalysisError(f"Rankings are available for: {', '.join(REGIONS)}.")
    region = next(k for k in REGIONS if k.lower() == region.strip().lower())
    start, end, prior = date(year, 1, 1), date(year + 1, 1, 1), date(year - 1, 1, 1)
    airports = {a.airport_id: a for a in repo.list_airports(region=region)}
    for state in states:  # every state file must cover both years, otherwise growth is not comparable
        some = next((a for a in airports.values() if a.state == state), None)
        if some:
            check_months(repo, snapshot_id, "BTS_T100", some, prior, end)
            check_months(repo, snapshot_id, "BTS_ONTIME", some, start, end)

    now = _yearly(repo, snapshot_id, list(airports), start, end)
    before = _yearly(repo, snapshot_id, list(airports), prior, start)
    passengers = {aid: now.get(aid, {}).get("passengers", 0) for aid in airports}
    eligible = [a for aid, a in airports.items() if passengers[aid] >= PRIMARY_AIRPORT_ENPLANEMENTS]
    small = sorted(((a, passengers[aid]) for aid, a in airports.items()
                    if 0 < passengers[aid] < PRIMARY_AIRPORT_ENPLANEMENTS), key=lambda x: -x[1])
    if not eligible:
        raise AnalysisError(f"No {region} airport had {PRIMARY_AIRPORT_ENPLANEMENTS:,} departing passengers in {year}.")

    ids = [a.airport_id for a in eligible]
    delays = repo.punctuality(snapshot_id, ids, start, end, "departure")
    forecast = repo.official_enplanements(snapshot_id, [a.code for a in eligible], [year, year + FORECAST_YEARS])

    values, info = {}, {}
    for a in eligible:
        n, p = now[a.airport_id], before.get(a.airport_id, {})
        d = delays.get(a.airport_id)
        coverage = Decimal(d.reported) / n["performed"] if d and n["performed"] else Decimal(0)
        f0, f5 = forecast.get((a.code, year)), forecast.get((a.code, year + FORECAST_YEARS))
        g5 = (Decimal(f5) / Decimal(f0)) ** (Decimal(1) / FORECAST_YEARS) - 1 if f0 and f5 else None
        values[a.airport_id] = {
            "growth": growth("passenger_growth", n["passengers"], p.get("passengers")).value,
            "occupancy": ratio("seat_occupancy", n["passengers"], n["seats"]).value,
            "forecast": g5,
            "delay": (ratio("departure_delay_rate", d.delays.delayed, d.delays.eligible).value
                      if d and coverage >= MIN_DELAY_COVERAGE else None),
        }
        info[a.airport_id] = {"passengers": n["passengers"], "coverage": coverage}

    full = rank(SCREEN_V1, values)
    reduced = rank(SCREEN_V1_REDUCED, values)
    spread = _rank_range(SCREEN_V1, values)

    by_id = {a.airport_id: a for a in eligible}
    main_rows = [_row(i + 1, by_id[aid], score, values[aid], SCREEN_V1, info[aid]) | {"rank_range": spread[aid]}
                 for i, (aid, score) in enumerate(full)]
    reduced_rows = [_row(i + 1, by_id[aid], score, values[aid], SCREEN_V1_REDUCED, info[aid])
                    for i, (aid, score) in enumerate(reduced)]
    unscored = [{"airport": a.code, "name": a.name, "passengers": info[a.airport_id]["passengers"],
                 "reason": _missing(values[a.airport_id], info[a.airport_id]["coverage"])}
                for a in eligible if a.airport_id not in dict(full)]
    unscored += [{"airport": a.code, "name": a.name, "passengers": n,
                  "reason": f"Fewer than {PRIMARY_AIRPORT_ENPLANEMENTS:,} departing passengers"} for a, n in small]

    top = [by_id[aid] for aid, _ in full[:3]]
    metrics = [metric(count("airports_screened", len(eligible), "airports"), "Airports screened")]
    metrics += [metric(count("screen_score", s, "points"), f"Screening score, {by_id[aid].code}",
                       f"screen_score_{by_id[aid].code}") for aid, s in full]
    metrics += [metric(count("screen_score_reduced", s, "points"), f"Two-indicator score, {by_id[aid].code}",
                       f"screen_score_reduced_{by_id[aid].code}") for aid, s in reduced]

    evidence = [e for st in states for e in repo.evidence(snapshot_id, "BTS_T100", st, prior, end)]
    evidence += repo.evidence(snapshot_id, "BTS_ONTIME", states[0], start, end)
    evidence += repo.evidence(snapshot_id, "FAA_TAF", states[0], start, end)

    return ToolResult(
        tool="rank", status="partial", title=f"{region} airports: pressure screening, {year}",
        summary=_summary(region, year, len(eligible), full, reduced, by_id, top),
        scope=ScopeView(airports=[a.code for a in eligible], start=start, end_exclusive=end,
                        direction="outbound", service="Scheduled passenger service",
                        parameters={"policy": SCREEN_V1.version, "min_passengers": PRIMARY_AIRPORT_ENPLANEMENTS}),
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
        ],
        limitations=[
            "A high score is a reason to investigate, not a finding that expansion is needed or profitable.",
            "No source here measures terminal capacity, so terminal congestion cannot be confirmed.",
            "Growth of a small airport can reflect a single new route.",
        ],
        evidence=dedupe(evidence))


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
    text = (f"Of {screened} {region} airports with at least {PRIMARY_AIRPORT_ENPLANEMENTS:,} departing passengers "
            f"in {year}, {len(full)} had all four screening indicators.")
    if top:
        lead = ", ".join(f"{name(a)} ({s:.1f})" for a, s in zip(top, [s for _, s in full[:3]], strict=False))
        text += f" The strongest pressure signals, with scores out of 100, were at {lead}."
    outside = [aid for aid, _ in reduced[:3] if aid not in dict(full)]
    if outside:
        text += (" On growth and seats filled alone, " + ", ".join(name(by_id[aid]) for aid in outside)
                 + " also ranks among the top three, but lacks delay data for the full score.")
    return text + (" These scores flag pressure, not proven need: without terminal capacity data no airport can "
                   "be confirmed as an expansion candidate.")
