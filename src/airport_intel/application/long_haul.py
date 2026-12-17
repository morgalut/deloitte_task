"""Share of an airport's departures that are long-haul, weighted by departures and split by service."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from airport_intel.application.ports import AnalyticsRepository, ServiceDepartures
from airport_intel.domain.airport import Airport
from airport_intel.domain.answer import ChartSpec, Column, ResultMetric, ScopeView, Table, ToolResult
from airport_intel.domain.errors import AnalysisError, PeriodNotCovered, UnknownAirport
from airport_intel.domain.metrics import ratio

SOURCE = "BTS_T100"
SENSITIVITY_MILES = (2500, 3000, 3500)


@dataclass(frozen=True)
class Population:
    key: str
    label: str
    includes: Callable[[ServiceDepartures], bool]


# BTS service classes: F scheduled passenger, G scheduled all-cargo, L charter passenger, P charter cargo.
POPULATIONS = (
    Population("scheduled_pax", "Scheduled passenger", lambda r: r.service_class == "F" and r.has_seats),
    Population("scheduled_cargo", "Scheduled cargo", lambda r: r.service_class == "G"),
    Population("pax_and_charter", "Scheduled and charter passenger",
               lambda r: r.service_class in ("F", "L") and r.has_seats),
    Population("all_reported", "All reported services", lambda r: True),
)


def calculate_long_haul(repo: AnalyticsRepository, *, snapshot_id: UUID, airport_code: str, start: date,
                        end_exclusive: date, threshold_miles: int = 3000) -> ToolResult:
    if not 1 <= threshold_miles <= 12_000:
        raise AnalysisError("The long-haul distance must be between 1 and 12,000 miles.")
    airport = repo.get_airport(airport_code.strip().upper())
    if airport is None:
        raise UnknownAirport(f"Airport '{airport_code}' is not in the loaded data.")
    _check_period(repo, snapshot_id, airport, start, end_exclusive)

    period = _period_label(start, end_exclusive)
    evidence = repo.evidence(snapshot_id, SOURCE, airport.state, start, end_exclusive)
    thresholds = sorted({*SENSITIVITY_MILES, threshold_miles})
    by_threshold = {t: repo.departures_by_service(snapshot_id, airport.airport_id, start, end_exclusive, t)
                    for t in thresholds}

    metrics: dict[str, ResultMetric] = {}
    rows = []
    for p in POPULATIONS:
        shares = {}
        for t, data in by_threshold.items():
            selected = [r for r in data if p.includes(r)]
            unknown = sum(r.unknown_distance for r in selected)
            known = sum(r.departures for r in selected) - unknown
            caveats = [f"{unknown:,} departures without a distance are excluded."] if unknown else []
            shares[t] = ratio(f"long_haul_share_{p.key}", sum(r.long_haul for r in selected), known,
                              caveats=caveats, evidence_ids=[e.id for e in evidence])
        chosen = shares[threshold_miles]
        metrics[p.key] = ResultMetric(label=f"Long-haul share: {p.label.lower()}", **chosen.model_dump())
        rows.append({"service": p.label, "departures": known, "long_haul": int(chosen.numerator),
                     "share": _cell(chosen.value), "unknown_distance": unknown,
                     **{f"share_{t}": _cell(m.value) for t, m in shares.items() if t != threshold_miles}})

    unknown_total = rows[-1]["unknown_distance"]
    headline, everything = metrics["scheduled_pax"], metrics["all_reported"]
    if everything.value is None:
        status = "insufficient_data"
    else:
        status = "partial" if headline.value is None or unknown_total else "ok"
    others = [t for t in thresholds if t != threshold_miles]

    limitations = [
        "Each nonstop leg is counted separately, so a flight that stops to refuel counts by the length of "
        "its next leg, not of the whole journey.",
        "Flights that return to the same airport are reported with a distance of zero and count as not "
        "long-haul.",
    ]
    if unknown_total:
        limitations.insert(0, f"{unknown_total:,} departures have no reported distance and are excluded from "
                              "every share.")
    return ToolResult(
        tool="long_haul", status=status, title=f"Long-haul departures from {airport.code}, {period}",
        summary=_summary(airport, period, threshold_miles, metrics),
        scope=ScopeView(airports=[airport.code], start=start, end_exclusive=end_exclusive,
                        direction="outbound",
                        service="Scheduled passenger (headline), cargo, charter and all",
                        parameters={"threshold_miles": threshold_miles}),
        metrics=list(metrics.values()),
        table=Table(rows=rows, columns=[
            Column(key="service", label="Service", kind="text"),
            Column(key="departures", label="Departures with known distance", kind="count"),
            Column(key="long_haul", label=f"Long-haul departures ({threshold_miles:,}+ mi)", kind="count"),
            Column(key="share", label=f"Long-haul share ({threshold_miles:,}+ mi)", kind="percent"),
            *[Column(key=f"share_{t}", label=f"Share at {t:,}+ mi", kind="percent") for t in others],
            Column(key="unknown_distance", label="Departures without distance (excluded)", kind="count")]),
        chart=ChartSpec(type="bar", title=f"Share of departures flying {threshold_miles:,}+ miles",
                        x="service", y=["share"], kind="percent"),
        assumptions=[
            f"Long-haul means a nonstop distance of at least {threshold_miles:,} statute miles. This cut-off "
            "is a design assumption, not an official definition; the table shows how other cut-offs change "
            "the result.",
            "The headline covers scheduled passenger flights, the usual meaning of 'flights'; cargo, charter "
            "and all-service shares are shown next to it.",
            "Shares are weighted by flights actually flown, not by number of routes, and cover departures "
            "only.",
        ],
        limitations=limitations, evidence=evidence)


def _check_period(repo: AnalyticsRepository, snapshot_id: UUID, airport: Airport, start: date,
                  end: date) -> None:
    if end <= start:
        raise AnalysisError("The end of the period must be after its start.")
    if start.day != 1 or end.day != 1:
        raise PeriodNotCovered("This data is monthly, so the period must consist of whole calendar months.")
    wanted = (end.year - start.year) * 12 + end.month - start.month
    found = repo.covered_months(snapshot_id, SOURCE, airport.airport_id, start, end)
    if found < wanted:
        raise PeriodNotCovered(f"Flight data for {airport.name} ({airport.code}) covers {found} of the "
                               f"{wanted} months in {_period_label(start, end)}. "
                               f"{_available(repo, snapshot_id, airport.state)}")


def _available(repo: AnalyticsRepository, snapshot_id: UUID, state: str) -> str:
    status = repo.snapshot_status() or {}
    parts = []
    if str(status.get("snapshot_id")) == str(snapshot_id):
        source = status.get("coverage", {}).get("sources", {}).get(SOURCE, {})
        parts = sorted((p["first"], p["last"]) for p in source.get("partitions", [])
                       if p["key"].startswith(f"{state}-") and p["first"] and p["last"])
    if not parts:
        return "No other period is available for this airport."
    spans: list[list[date]] = []
    for first, last in parts:
        begin, end = date.fromisoformat(first), _next_month(date.fromisoformat(last))
        if spans and begin <= spans[-1][1]:
            spans[-1][1] = max(end, spans[-1][1])
        else:
            spans.append([begin, end])
    return f"Available: {', '.join(_period_label(*s) for s in spans)}."


def _next_month(d: date) -> date:
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1)


def _period_label(start: date, end_exclusive: date) -> str:
    last = end_exclusive - timedelta(days=1)
    if start.month == 1 and last.month == 12:
        first, final = str(start.year), str(last.year)
    else:
        first, final = f"{start:%B %Y}", f"{last:%B %Y}"
    return first if first == final else f"{first} to {final}"


def _cell(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _percent(value: Decimal) -> str:
    # A few long-haul flights among thousands must not read as none.
    return "less than 0.1%" if 0 < value < Decimal("0.0005") else f"{value * 100:.1f}%"


def _summary(airport: Airport, period: str, threshold: int, m: dict[str, ResultMetric]) -> str:
    where = f"{airport.name} ({airport.code})"
    when = f"From {period}" if " to " in period else f"In {period}"
    pax, cargo, everything = m["scheduled_pax"], m["scheduled_cargo"], m["all_reported"]
    if everything.value is None:
        return (f"{when}, no departures with a known distance were reported from {where}, so a long-haul "
                "share cannot be calculated.")
    definition = f"nonstop flights of {threshold:,} miles or more"
    if pax.value is None:
        first = (f"{when}, {where} had no scheduled passenger departures with a known distance, so their "
                 f"long-haul share ({definition}) cannot be calculated.")
    else:
        first = (f"{when}, {_percent(pax.value)} of scheduled passenger departures from {where} were "
                 f"long-haul, defined here as {definition} ({pax.numerator:,} of {pax.denominator:,}).")
    total = f"{_percent(everything.value)} for all reported flights, including cargo and charter"
    if cargo.value is None:
        return (f"{first} The share was {total}; no scheduled cargo departures with a known distance were "
                "reported.")
    return f"{first} The share was {_percent(cargo.value)} for scheduled cargo flights and {total}."
