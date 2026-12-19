"""Period checks and the few formatting helpers shared by the analyses."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from airport_intel.application.ports import AnalyticsRepository
from airport_intel.domain.airport import Airport
from airport_intel.domain.errors import AnalysisError, PeriodNotCovered

# Written out because strftime's month names follow the process locale.
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


def check_months(repo: AnalyticsRepository, snapshot_id: UUID, source: str, airport: Airport, start: date,
                 end: date) -> None:
    """Every month of the period must be in the loaded files for this airport."""
    if end <= start:
        raise AnalysisError("The end of the period must be after its start.")
    if start.day != 1 or end.day != 1:
        raise PeriodNotCovered("This data is monthly, so the period must consist of whole calendar months.")
    wanted = (end.year - start.year) * 12 + end.month - start.month
    found = repo.covered_months(snapshot_id, source, airport.airport_id, start, end)
    if found < wanted:
        raise PeriodNotCovered(f"Flight data for {airport.name} ({airport.code}) covers {found} of the "
                               f"{wanted} months in {period_label(start, end)}. "
                               f"{_available(repo, snapshot_id, source, airport.state)}")


def _available(repo: AnalyticsRepository, snapshot_id: UUID, source: str, state: str) -> str:
    status = repo.snapshot_status() or {}
    parts = []
    if str(status.get("snapshot_id")) == str(snapshot_id):
        loaded = status.get("coverage", {}).get("sources", {}).get(source, {})
        parts = sorted((p["first"], p["last"]) for p in loaded.get("partitions", [])
                       if p["first"] and p["last"] and _covers(p, source, state))
    if not parts:
        return "No other period is available for this airport."
    spans: list[list[date]] = []
    for first, last in parts:
        begin, end = date.fromisoformat(first), _next_month(date.fromisoformat(last))
        if spans and begin <= spans[-1][1]:
            spans[-1][1] = max(end, spans[-1][1])
        else:
            spans.append([begin, end])
    return f"Available: {', '.join(period_label(*s) for s in spans)}."


def _covers(partition: dict, source: str, state: str) -> bool:
    if source == "BTS_T100":
        return partition["key"].startswith(f"{state}-")
    scope = partition.get("scope")  # the states kept when loading; blank or absent = not restricted
    return not scope or state in scope.split("+")


def _next_month(d: date) -> date:
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1)


def period_label(start: date, end_exclusive: date) -> str:
    last = end_exclusive - timedelta(days=1)
    if start.month == 1 and last.month == 12:
        first, final = str(start.year), str(last.year)
    else:
        first, final = month_name(start), month_name(last)
    return first if first == final else f"{first} to {final}"


def month_label(d: date) -> str:
    """'Jan 2025', as every table shows months. For display only: these strings do not sort by date."""
    return f"{MONTHS[d.month - 1][:3]} {d.year}"


def month_name(d: date) -> str:
    """'January 2025', for sentences."""
    return f"{MONTHS[d.month - 1]} {d.year}"


def cell(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def percent(value: Decimal) -> str:
    # A few long-haul flights among thousands must not read as none.
    return "less than 0.1%" if 0 < value < Decimal("0.0005") else f"{value * 100:.1f}%"
