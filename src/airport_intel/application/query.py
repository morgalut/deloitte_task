"""Flexible tables from a structured query (design section 10.2).

A QuerySpec names a subject, dimensions and metrics from the registry below; nothing in it is SQL. The
infrastructure compiler turns it into one parameterized SELECT over an approved view. Ratios are always sums
divided by sums, and the count behind each ratio is added to the table so that a high rate on few flights shows.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from airport_intel.application.periods import check_months, month_label, percent, period_label
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.application.results import dedupe
from airport_intel.domain.airport import REGIONS, STATE_NAMES, Airport
from airport_intel.domain.answer import ChartSpec, Column, ScopeView, Table, ToolResult
from airport_intel.domain.contracts import Contract, Evidence, ServiceScope
from airport_intel.domain.errors import AnalysisError, InvalidQuery, UnknownAirport

MAX_LIMIT, DEFAULT_LIMIT = 50, 10
MAX_AIRPORTS = 10

Subject = Literal["traffic", "routes", "delays"]
Dimension = Literal["airport", "state", "month", "destination", "destination_country"]
Metric = Literal["passengers", "seats", "departures", "seat_occupancy", "flights", "eligible_flights",
                 "cancellation_rate", "delay_rate", "average_delay"]
Kind = Literal["count", "percent", "number"]


@dataclass(frozen=True)
class MetricDef:
    label: str
    # percent values are fractions, 0.0 to 1.0 and not 0 to 100: 0.253 is shown as 25.3%.
    kind: Kind
    numerator: str  # view column, summed
    denominator: str | None = None  # view column, summed; None for a plain count
    basis: Metric | None = None  # the count shown next to a ratio; it must sum the ratio's denominator


@dataclass(frozen=True)
class SubjectDef:
    view: str
    source_id: str
    title: str
    dimensions: dict[str, str]  # dimension -> view column
    metrics: dict[str, MetricDef]


DIMENSION_LABELS: dict[str, str] = {"airport": "Airport", "state": "State", "month": "Month",
                                    "destination": "Destination", "destination_country": "Destination country"}
_TRAFFIC = {
    "passengers": MetricDef("Passengers", "count", "passengers"),
    "seats": MetricDef("Seats", "count", "seats"),
    "departures": MetricDef("Departures", "count", "departures"),
    "seat_occupancy": MetricDef("Seats filled", "percent", "passengers", "seats", basis="seats"),
}
_OWN = {"airport": "airport_code", "state": "state", "month": "month"}

# The whole surface a query can reach. A name that is not here cannot become SQL.
SUBJECTS: dict[str, SubjectDef] = {
    "traffic": SubjectDef("analytics.airport_monthly", "BTS_T100", "Departing traffic", _OWN, _TRAFFIC),
    "routes": SubjectDef("analytics.route_monthly", "BTS_T100", "Departing traffic",
                         {**_OWN, "destination": "destination_code",
                          "destination_country": "destination_country"}, _TRAFFIC),
    "delays": SubjectDef("analytics.delay_monthly", "BTS_ONTIME", "Delays and cancellations", _OWN, {
        "flights": MetricDef("Flights reported", "count", "reported"),
        "eligible_flights": MetricDef("Eligible flights", "count", "eligible"),
        "cancellation_rate": MetricDef("Share cancelled", "percent", "cancelled", "reported", basis="flights"),
        "delay_rate": MetricDef("Share delayed 15+ min", "percent", "delayed", "eligible",
                                basis="eligible_flights"),
        "average_delay": MetricDef("Average delay, minutes (early = 0)", "number", "late_minutes", "eligible",
                                   basis="eligible_flights")}),
}


class QueryChoice(Contract):
    """What to show. Airports, region and period come from the plan."""

    subject: Subject = Field(description="traffic: totals per airport. routes: per destination. delays: "
                                         "punctuality.")
    dimensions: list[Dimension] = Field(min_length=1, max_length=2, description="One row per combination.")
    metrics: list[Metric] = Field(min_length=1, max_length=4)
    sort_by: Metric | Literal["month"] | None = Field(
        default=None, description="One of the metrics, or 'month'. Default: 'month' (oldest first) when the only "
                                  "dimension is 'month'; otherwise the first metric (highest first).")
    descending: bool = Field(default=True, description="Ignored when the default order is 'month'.")
    # The bounds are advertised here but checked in QuerySpec, so a wrong limit is explained, not a parse failure.
    limit: Annotated[int, Field(json_schema_extra={"minimum": 1, "maximum": MAX_LIMIT})] | None = Field(
        default=None, description=f"Rows to show, 1-{MAX_LIMIT}. Default: {DEFAULT_LIMIT}, or every month when the "
                                  "only dimension is 'month'.")
    service: ServiceScope = Field(
        default="scheduled_pax", description="Only with subject 'traffic' or 'routes'; leave the default for "
                                             "'delays'.")
    movement: Literal["departure", "arrival"] = Field(
        default="departure", description="Only with subject 'delays'; traffic and routes count departures only.")


class QuerySpec(Contract):
    """A checked query: every name is in the registry for its subject."""

    choice: QueryChoice
    airports: tuple[str, ...] = Field(default=(), max_length=MAX_AIRPORTS)  # codes; empty = all in states
    states: tuple[str, ...] = Field(min_length=1)
    start: date
    end_exclusive: date

    @model_validator(mode="after")
    def _allowed(self) -> QuerySpec:
        c, subject = self.choice, SUBJECTS[self.choice.subject]
        for what, names, allowed in (("dimension", c.dimensions, subject.dimensions),
                                     ("metric", c.metrics, subject.metrics)):
            if unknown := [n for n in names if n not in allowed]:
                raise ValueError(f"{what} {', '.join(unknown)} is not available for {c.subject}")
            if len(set(names)) != len(names):
                raise ValueError(f"a {what} is listed twice")
        if c.sort_by == "month" and "month" not in c.dimensions:
            raise ValueError("sorting by month needs the month dimension")
        if c.sort_by not in (None, "month", *c.metrics):
            raise ValueError("the sort metric must be one of the metrics")
        # Compared with the default, not model_fields_set: a model may spell the default out.
        unused, only_for = ("service", "traffic and routes") if c.subject == "delays" else ("movement", "delays")
        if getattr(c, unused) != QueryChoice.model_fields[unused].default:
            raise ValueError(f"the {unused} choice applies only to {only_for}, not to {c.subject}")
        if c.limit is not None and not 1 <= c.limit <= MAX_LIMIT:
            raise ValueError(f"the limit must be between 1 and {MAX_LIMIT}")
        if self.end_exclusive <= self.start or self.start.day != 1 or self.end_exclusive.day != 1:
            raise ValueError("the period must be whole months")
        return self

    @property
    def subject(self) -> SubjectDef:
        return SUBJECTS[self.choice.subject]

    @property
    def columns(self) -> list[Metric]:
        """The metrics to select: those asked for, then the counts behind the ratios."""
        out = list(self.choice.metrics)
        for m in self.choice.metrics:
            basis = self.subject.metrics[m].basis
            if basis and basis not in out:
                out.append(basis)
        return out

    @property
    def sort(self) -> Metric | Literal["month"]:
        if self.choice.sort_by:
            return self.choice.sort_by
        return "month" if self.choice.dimensions == ["month"] else self.choice.metrics[0]

    @property
    def descending(self) -> bool:
        # A month table nobody asked to sort reads oldest first.
        return self.choice.descending if self.choice.sort_by or self.sort != "month" else False

    @property
    def limit(self) -> int:
        if self.choice.limit is not None:
            return self.choice.limit
        if self.choice.dimensions == ["month"]:  # a year must not stop in October
            months = (self.end_exclusive.year - self.start.year) * 12 + self.end_exclusive.month - self.start.month
            return min(months, MAX_LIMIT)
        return DEFAULT_LIMIT

    @property
    def query_id(self) -> str:
        """The same for every spelling of the same query. Dimension and metric order shape the table, so they count."""
        c = self.choice
        parameter = "movement" if c.subject == "delays" else "service"
        effective = {
            "subject": c.subject, "dimensions": c.dimensions, "metrics": c.metrics, "sort": self.sort,
            "descending": self.descending, "limit": self.limit, parameter: getattr(c, parameter),
            "airports": sorted({a.strip().upper() for a in self.airports}), "states": sorted(set(self.states)),
            "start": self.start.isoformat(), "end_exclusive": self.end_exclusive.isoformat()}
        payload = json.dumps(effective, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()[:12]


def states_of(region: str | None, loaded: list[str]) -> list[str]:
    """States of a region or of one state, by name or code. None or blank means every loaded state."""
    loaded = sorted({s.strip().upper() for s in loaded})
    if not loaded:
        raise AnalysisError("No data is currently loaded.")
    if region is None or not region.strip():
        return loaded
    name = region.strip().lower()
    regions = {k.lower(): list(v) for k, v in REGIONS.items()}
    by_name = {label.lower(): [code] for code, label in STATE_NAMES.items()}
    found = regions.get(name) or by_name.get(name) or [name.upper()]
    missing = [s for s in found if s not in loaded]
    if not missing:
        return found
    if len(missing) < len(found):
        problem = f"'{region.strip()}' is only partly loaded: there is no data for {_state_names(missing)}."
    else:
        problem = f"No data is loaded for '{region.strip()}'."
    available = [k for k, v in REGIONS.items() if set(v) <= set(loaded)]
    raise AnalysisError(f"{problem} Available: {', '.join([*available, _state_names(loaded)])}.")


def _state_names(codes: list[str]) -> str:
    return ", ".join(STATE_NAMES.get(c, c) for c in codes)


def _airports(codes: list[str], known: list[Airport]) -> list[Airport]:
    """The airports in the order given, each once."""
    cleaned = list(dict.fromkeys(c.strip().upper() for c in codes))
    if "" in cleaned:
        raise AnalysisError("An airport code is blank.")
    if len(cleaned) > MAX_AIRPORTS:
        raise AnalysisError(f"A table covers at most {MAX_AIRPORTS} named airports; {len(cleaned)} were given.")
    by_code = {a.code: a for a in known}
    if missing := [f"'{c}'" for c in cleaned if c not in by_code]:
        one = len(missing) == 1
        raise UnknownAirport(f"Airport{'' if one else 's'} {', '.join(missing)} {'is' if one else 'are'} not in "
                             "the loaded data.")
    return [by_code[c] for c in cleaned]


def query_table(repo: AnalyticsRepository, *, snapshot_id: UUID, choice: QueryChoice, airport_codes: list[str],
                region: str | None, start: date, end_exclusive: date) -> ToolResult:
    """Covers the named airports, or else every airport of the region (None: all loaded states)."""
    region = (region or "").strip() or None
    if airport_codes and region:
        raise InvalidQuery("Name either airports or a region, not both.")
    known = repo.list_airports()
    chosen = _airports(airport_codes, known)
    states = sorted({a.state for a in chosen}) if chosen else states_of(region, [a.state for a in known])
    try:
        spec = QuerySpec(choice=choice, airports=tuple(a.code for a in chosen), states=tuple(states), start=start,
                         end_exclusive=end_exclusive)
    except ValueError as e:
        raise InvalidQuery(f"This table cannot be built: {_reason(e)}.") from e

    # Coverage and evidence are per file. A T-100 file covers every airport of one state and an On-Time file
    # every loaded state, so the first airport of each state speaks for the rest.
    witnesses: dict[str, Airport] = {}
    for a in sorted(chosen or known, key=lambda a: (a.state, a.code)):
        if a.state in states:
            witnesses.setdefault(a.state, a)
    source = spec.subject.source_id
    for a in witnesses.values():
        check_months(repo, snapshot_id, source, a, start, end_exclusive)

    found = repo.run_query(snapshot_id, spec)
    rows = [{k: month_label(v) if isinstance(v, date) else v for k, v in r.items()} for r in found[:spec.limit]]
    evidence = dedupe([e for state in witnesses
                       for e in repo.evidence(snapshot_id, source, state, start, end_exclusive)])
    where = ", ".join(spec.airports) or region or "all loaded airports"
    return _result(spec, rows, more=len(found) > spec.limit, where=where, evidence=evidence)


def _reason(e: ValueError) -> str:
    errors = getattr(e, "errors", None)
    return "; ".join(x["msg"].removeprefix("Value error, ") for x in errors()) if errors else str(e)


def _summary(spec: QuerySpec, rows: list[dict[str, Any]], more: bool, where: str) -> str:
    c, subject = spec.choice, spec.subject
    period = period_label(spec.start, spec.end_exclusive)
    if not rows:
        return f"No rows were reported for {subject.title.lower()} ({where}) in {period}."
    by = " and ".join(DIMENSION_LABELS[d].lower() for d in c.dimensions)
    size = f"{len(rows)} row{'' if len(rows) == 1 else 's'}"
    if more:
        size = f"showing the first {size} (more match)"
    if spec.sort == "month":
        order = f"month, {'latest' if spec.descending else 'oldest'} first"
    else:
        order = f"{subject.metrics[spec.sort].label.lower()}, {'highest' if spec.descending else 'lowest'} first"
    first = ", ".join("not reported" if rows[0][d] in (None, "") else str(rows[0][d]) for d in c.dimensions)
    metric = subject.metrics[c.metrics[0]]
    value = _text(rows[0][c.metrics[0]], metric.kind)
    if metric.basis:
        value += f" ({_basis(rows[0][metric.basis], subject.metrics[metric.basis])})"
    return (f"{subject.title} for {where} by {by}, {period}: {size}, sorted by {order}. "
            f"The first row is {first}: {metric.label.lower()} {value}.")


def _basis(count: Decimal | float | int | None, metric: MetricDef) -> str:
    """The count a rate rests on, e.g. 'based on 42 eligible flights'."""
    label = metric.label.lower()
    if count is None:
        return f"number of {label} not available"
    if count == 1:
        label = label.replace("flights", "flight").replace("seats", "seat")
    return f"based on {_text(count, metric.kind)} {label}"


def _result(spec: QuerySpec, rows: list[dict[str, Any]], *, more: bool, where: str,
            evidence: list[Evidence]) -> ToolResult:
    c, subject = spec.choice, spec.subject
    period = period_label(spec.start, spec.end_exclusive)
    by = " and ".join(DIMENSION_LABELS[d].lower() for d in c.dimensions)
    if c.subject == "delays":
        service = "Domestic flights of the larger US airlines"
        direction = "outbound" if c.movement == "departure" else "inbound"
        assumptions = ["A flight is delayed when it is 15 or more minutes late. The delay measures count eligible "
                       "flights only: not cancelled, not diverted and with a recorded delay. The cancellation rate "
                       "counts every reported flight."]
        limitations = ["Delay records cover domestic flights of the larger US airlines only. An airport without "
                       "such flights is absent from the table, which does not mean it had no delays."]
    else:
        service, direction = c.service, "outbound"
        assumptions = ["Passengers are counted per nonstop flight leg, so a journey with a connection is counted "
                       "on each leg."]
        limitations = []
    if any(subject.metrics[m].denominator for m in c.metrics):
        assumptions.append("Each rate is a sum divided by a sum over the whole row, not an average of averages. "
                           "The count behind it is in the same row.")
        limitations.append("A rate based on few flights or seats can be extreme; check the count next to it.")
    if more:
        limitations.append(f"Only the first {len(rows)} rows are shown; more rows match.")

    chart = None
    if len(c.dimensions) == 1 and len(rows) > 1:
        metric = subject.metrics[c.metrics[0]]
        # A line is drawn left to right in row order, so only an oldest-first table may be one.
        chart = ChartSpec(type="line" if spec.sort == "month" and not spec.descending else "bar",
                          title=f"{metric.label} by {by}", x=c.dimensions[0], y=[c.metrics[0]], kind=metric.kind)
    return ToolResult(
        tool="query", status="ok" if rows else "insufficient_data", title=f"{subject.title} by {by}, {period}",
        summary=_summary(spec, rows, more, where),
        scope=ScopeView(airports=list(spec.airports), start=spec.start, end_exclusive=spec.end_exclusive,
                        direction=direction, service=service,
                        parameters={"states": ", ".join(spec.states), "query_id": spec.query_id}),
        metrics=[],
        table=Table(rows=rows, columns=[
            *(Column(key=d, label=DIMENSION_LABELS[d], kind="text") for d in c.dimensions),
            *(Column(key=m, label=subject.metrics[m].label, kind=subject.metrics[m].kind) for m in spec.columns)]),
        chart=chart, assumptions=assumptions, limitations=limitations, evidence=evidence)


def _text(value: Decimal | float | int | None, kind: Kind) -> str:
    if value is None or not math.isfinite(value):
        return "not available"
    if kind == "percent":
        return percent(Decimal(str(value)))
    return f"{value:,.0f}" if kind == "count" else f"{value:,.1f}"
