"""Side-by-side punctuality and traffic of two to six airports over the same period and population."""
from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from airport_intel.application.analytics.statistics import (
    cancellation_rate,
    delay_rate,
    delay_record_coverage,
    mean_delay_when_delayed,
    seat_occupancy,
)
from airport_intel.application.periods import cell, check_months, percent, period_label
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.application.results import dedupe, facts_section, metric, name
from airport_intel.domain.answer import ChartSpec, Column, ScopeView, Table, ToolResult
from airport_intel.domain.errors import AnalysisError, UnknownAirport
from airport_intel.domain.metrics import count, ratio

# (key, label, short name); higher is worse for all three.
MEASURES = (("departure_delay", "departures delayed 15+ minutes", "departure delays"),
            ("arrival_delay", "arrivals delayed 15+ minutes", "arrival delays"),
            ("cancellations", "departures cancelled", "cancellations"))


def compare_airports(repo: AnalyticsRepository, *, snapshot_id: UUID, airport_codes: list[str], start: date,
                     end_exclusive: date) -> ToolResult:
    codes = list(dict.fromkeys(c.strip().upper() for c in airport_codes))
    if not 2 <= len(codes) <= 6:
        raise AnalysisError("A comparison needs between two and six different airports.")
    airports = []
    for code in codes:
        if (a := repo.get_airport(code)) is None:
            raise UnknownAirport(f"Airport '{code}' is not in the loaded data.")
        check_months(repo, snapshot_id, "BTS_ONTIME", a, start, end_exclusive)
        check_months(repo, snapshot_id, "BTS_T100", a, start, end_exclusive)
        airports.append(a)
    ids = [a.airport_id for a in airports]
    dep = repo.punctuality(snapshot_id, ids, start, end_exclusive, "departure")
    arr = repo.punctuality(snapshot_id, ids, start, end_exclusive, "arrival")
    traffic: dict[int, list] = {}
    for t in repo.monthly_traffic(snapshot_id, ids, start, end_exclusive):
        traffic.setdefault(t.airport_id, []).append(t)

    period = period_label(start, end_exclusive)
    metrics, rows, values = [], [], {}
    for a in airports:
        d, r, t = dep.get(a.airport_id), arr.get(a.airport_id), traffic.get(a.airport_id, [])
        pax, seats = sum(x.passengers for x in t) if t else None, sum(x.seats for x in t) if t else None
        performed = sum(x.performed for x in t) if t else None
        none = count("missing", None, "fraction")
        m = {
            "departure_delay": delay_rate("departure", d.delays) if d else none,
            "arrival_delay": delay_rate("arrival", r.delays) if r else none,
            "cancellations": cancellation_rate(d.cancelled, d.reported) if d else none,
            "delay_minutes": mean_delay_when_delayed("departure", d.delays) if d else none,
            "occupancy": seat_occupancy(pax, seats),
        }
        values[a.code] = m
        labels = {"departure_delay": "Departures delayed 15+ min", "arrival_delay": "Arrivals delayed 15+ min",
                  "cancellations": "Departures cancelled", "delay_minutes": "Average delay of delayed departures",
                  "occupancy": "Seats filled on departing passenger flights"}
        metrics += [metric(v, f"{labels[k]}, {a.code}", f"{k}_{a.code}") for k, v in m.items()]
        rows.append({
            "airport": a.code, "name": a.name, "departures": performed, "passengers": pax,
            "departure_delay": cell(m["departure_delay"].value), "arrival_delay": cell(m["arrival_delay"].value),
            "cancellations": cell(m["cancellations"].value), "delay_minutes": cell(m["delay_minutes"].value),
            "occupancy": cell(m["occupancy"].value),
            "coverage": cell(delay_record_coverage(d.reported, d.cancelled, performed)) if d else None,
        })

    all_facts = {a.code: repo.verified_facts(a.code) for a in airports}
    facts, fact_evidence = facts_section([f for fs in all_facts.values() for f in fs])
    cap_notes = []
    for a in airports:
        if (use := _cap_use(a, all_facts[a.code], rows, start, end_exclusive)) is not None:
            estimate, cap, m = use
            metrics.append(m)
            cap_notes.append(f"{a.code} served an estimated {estimate / 1_000_000:.1f} million passengers, against a "
                             f"legal cap of {cap / 1_000_000:.1f} million for {start.year}.")
    evidence = [e for a in airports for src in ("BTS_ONTIME", "BTS_T100")
                for e in repo.evidence(snapshot_id, src, a.state, start, end_exclusive)]
    missing = any(v.value is None for m in values.values() for v in m.values())
    return ToolResult(
        tool="compare", status="partial" if missing else "ok",
        title=f"Delays and cancellations: {', '.join(codes)}, {period}",
        summary=_summary(airports, period, values, cap_notes),
        scope=ScopeView(airports=codes, start=start, end_exclusive=end_exclusive, direction="both",
                        service="Domestic flights of US reporting airlines; seats from scheduled passenger "
                                "service"),
        metrics=metrics,
        table=Table(rows=rows, columns=[Column(key=k, label=lbl, kind=kind) for k, lbl, kind in (
            ("airport", "Airport", "text"), ("name", "Name", "text"),
            ("departures", "Passenger departures flown", "count"), ("passengers", "Departing passengers", "count"),
            ("departure_delay", "Departures delayed 15+ min", "percent"),
            ("arrival_delay", "Arrivals delayed 15+ min", "percent"),
            ("cancellations", "Departures cancelled", "percent"),
            ("delay_minutes", "Average delay when delayed (min)", "number"),
            ("occupancy", "Seats filled", "percent"),
            ("coverage", "Departures with delay records", "percent"))]),
        chart=ChartSpec(type="bar", title="Delayed and cancelled flights", x="airport",
                        y=["departure_delay", "arrival_delay", "cancellations"], kind="percent"),
        sections=[facts] if facts else [],
        assumptions=[
            "Delayed means 15 minutes or more behind schedule, the US Department of Transportation definition.",
            "Delay rates count only flights that operated and were not diverted; cancellation rates count all "
            "reported flights.",
            "All airports are measured over the same months with the same definitions.",
        ],
        limitations=[
            "Delay records cover domestic flights of the larger US airlines only; the last column shows how "
            "much of each airport's departing passenger service that is.",
            "Delays and cancellations show operational congestion. They do not measure how crowded the "
            "terminal is or how much more traffic the airport could handle.",
            "Delays can start elsewhere: a late incoming aircraft makes the next departure late.",
        ],
        evidence=dedupe(evidence + fact_evidence))


def _cap_use(a, facts, rows, start: date, end: date):
    """Estimated passengers against an annual cap. Only whole calendar years inside the cap's validity."""
    if (start.month, start.day, end.month, end.day, end.year - start.year) != (1, 1, 1, 1, 1):
        return None
    def fits(f) -> bool:  # unconditional, and valid for the whole period
        return (f.metric_id == "annual_passenger_cap" and bool(f.value) and not f.condition.get("applies_if")
                and f.valid_from is not None and f.valid_to is not None
                and f.valid_from <= start and end <= f.valid_to + timedelta(days=1))

    cap = next((f for f in facts if fits(f)), None)
    departing = next((r["passengers"] for r in rows if r["airport"] == a.code), None)
    if cap is None or not departing:
        return None
    estimate = 2 * departing
    m = ratio("passenger_cap_use", estimate, cap.value, caveats=[
        "Estimate: departing passengers doubled to include arrivals; the cap counts both."])
    used = metric(m.model_copy(update={"state": "estimated"}), f"Share of passenger cap used, {a.code}",
                  f"passenger_cap_use_{a.code}")
    return estimate, cap.value, used


def _summary(airports, period, values, cap_notes: list[str]) -> str:
    when = f"From {period}" if " to " in period else f"In {period}"
    text = f"{when}, comparing {' and '.join(name(a) for a in airports)}:"
    higher: dict[str, list[str]] = {}
    for key, label, short in MEASURES:
        known = {a.code: values[a.code][key].value for a in airports if values[a.code][key].value is not None}
        if not known:
            text += f" {label}: not available;"
            continue
        text += f" {label}: " + ", ".join(f"{percent(v)} at {c}" for c, v in known.items()) + ";"
        top = max(known.values())
        if list(known.values()).count(top) == 1:
            higher.setdefault(next(c for c, v in known.items() if v == top), []).append(short)
    text = text.rstrip(";") + "."
    if len(higher) == 1 and sum(map(len, higher.values())) == len(MEASURES):
        text += f" {next(iter(higher))} was highest on all three measures."
    elif higher:
        text += " " + "; ".join(f"{c} was highest for {' and '.join(m)}" for c, m in higher.items()) + "."
    for note in cap_notes:
        text += f" {note}"
    return text + " These figures describe operational congestion, not terminal capacity."
