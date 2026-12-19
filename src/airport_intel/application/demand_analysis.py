"""Demand and service shortfall at one airport (design 8.2): what was measured, what explains it, what is unknown."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

from airport_intel.application.analytics.statistics import cancellation_rate, scheduled_shortfall, seat_occupancy
from airport_intel.application.periods import (
    MONTHS,
    cell,
    check_months,
    month_label,
    month_name,
    percent,
    period_label,
)
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.application.results import dedupe, facts_section, metric, name
from airport_intel.domain.answer import ChartSpec, Column, ScopeView, Section, Table, ToolResult
from airport_intel.domain.errors import UnknownAirport
from airport_intel.domain.metrics import count, ratio

CAUSES = {"nas": "Air traffic system (includes most weather)", "late_aircraft": "Late-arriving aircraft",
          "carrier": "Airline", "weather": "Extreme weather", "security": "Security"}
SHORT = {"nas": "the air traffic system", "late_aircraft": "late-arriving aircraft", "carrier": "the airlines",
         "weather": "extreme weather", "security": "security"}
REASONS = {"A": "Airline", "B": "Weather", "C": "Air traffic system", "D": "Security", "unknown": "Not given"}
FORECAST_YEARS = 5


def analyze_demand(repo: AnalyticsRepository, *, snapshot_id: UUID, airport_code: str, start: date,
                   end_exclusive: date) -> ToolResult:
    a = repo.get_airport(airport_code.strip().upper())
    if a is None:
        raise UnknownAirport(f"Airport '{airport_code}' is not in the loaded data.")
    check_months(repo, snapshot_id, "BTS_T100", a, start, end_exclusive)
    check_months(repo, snapshot_id, "BTS_ONTIME", a, start, end_exclusive)
    period = period_label(start, end_exclusive)

    months = repo.monthly_traffic(snapshot_id, [a.airport_id], start, end_exclusive)
    sched, flown = sum(t.us_scheduled for t in months), sum(t.us_performed for t in months)
    foreign = sum(t.foreign_performed for t in months)
    pax, seats = sum(t.passengers for t in months), sum(t.seats for t in months)
    occupancy = seat_occupancy(pax, seats)
    peak = max(months, key=lambda t: (Decimal(t.passengers) / t.seats if t.seats else -1, t.month), default=None)
    shortfall = scheduled_shortfall(sched, flown)
    share = ratio("scheduled_shortfall_rate", sched - flown, sched)
    dep = repo.punctuality(snapshot_id, [a.airport_id], start, end_exclusive, "departure").get(a.airport_id)
    cancels = cancellation_rate(dep.cancelled, dep.reported) if dep else count("cancellation_rate", None, "fraction")
    fy = start.year
    official = repo.official_enplanements(snapshot_id, [a.code], [fy, fy + FORECAST_YEARS])
    f0, f5 = official.get((a.code, fy)), official.get((a.code, fy + FORECAST_YEARS))
    yearly = ((Decimal(f5) / Decimal(f0)) ** (Decimal(1) / FORECAST_YEARS) - 1) if f0 and f5 else None
    forecast = count("faa_forecast_growth", yearly, "fraction per year",
                     caveats=[f"FAA forecast of enplanements, fiscal {fy} to {fy + FORECAST_YEARS}."])
    if yearly is not None:  # an official forecast, not an observed value
        forecast = forecast.model_copy(update={"state": "forecast"})
    latent = count("latent_demand", None, "passengers", caveats=[
        "Not identifiable from public traffic data: trips that were never booked or scheduled leave no record."])

    metrics = [
        metric(shortfall, "Scheduled passenger departures not flown (US airlines)"),
        metric(share, "Share of scheduled departures not flown"),
        metric(count("us_scheduled", sched, "departures"), "Scheduled passenger departures (US airlines)"),
        metric(count("us_performed", flown, "departures"), "Passenger departures flown (US airlines)"),
        metric(cancels, "Departures cancelled (delay records)"),
        metric(occupancy, "Seats filled on departing passenger flights"),
        metric(forecast, "FAA forecast passenger growth per year"),
        metric(latent, "Unmet (latent) demand"),
    ]
    if peak and peak.seats:
        metrics.append(metric(seat_occupancy(peak.passengers, peak.seats), f"Seats filled in {month_name(peak.month)}",
                              "peak_month_occupancy"))

    causes = repo.delay_minutes_by_cause(snapshot_id, a.airport_id, start, end_exclusive)
    total_minutes = sum(causes.values())
    cause_rows = [{"cause": CAUSES[k], "minutes": v, "share": cell(Decimal(v) / total_minutes)}
                  for k, v in sorted(causes.items(), key=lambda x: -x[1])] if total_minutes else []
    reasons = repo.cancellations_by_reason(snapshot_id, a.airport_id, start, end_exclusive)
    total_cancel = sum(reasons.values())
    reason_rows = [{"reason": REASONS.get(k, k), "flights": v, "share": cell(Decimal(v) / total_cancel)}
                   for k, v in reasons.items()]
    if total_minutes:
        metrics += [metric(ratio(f"delay_cause_share_{k}", v, total_minutes),
                           f"Share of arrival delay minutes: {CAUSES[k].lower()}") for k, v in causes.items()]

    facts, fact_evidence = facts_section(repo.verified_facts(a.code))
    sections = [
        Section(title="Reported causes of arrival delays",
                note="Minutes of delay on arriving flights 15+ minutes late, as reported by the airlines.",
                table=Table(rows=cause_rows, columns=[
                    Column(key="cause", label="Cause", kind="text"),
                    Column(key="minutes", label="Delay minutes", kind="count"),
                    Column(key="share", label="Share", kind="percent")])),
        Section(title="Reasons for cancelled departures", table=Table(rows=reason_rows, columns=[
            Column(key="reason", label="Reason", kind="text"), Column(key="flights", label="Flights", kind="count"),
            Column(key="share", label="Share", kind="percent")])),
        Section(title="What estimating unmet demand would need",
                note="Unmet (latent) demand is not estimated: public traffic data records trips that happened.",
                table=Table(columns=[Column(key="data", label="Data", kind="text"),
                                     Column(key="why", label="Why", kind="text")], rows=[
                    {"data": "Peak-hour runway and terminal capacity", "why": "Shows when demand is turned away"},
                    {"data": "Slot or gate requests that were refused", "why": "Direct evidence of unserved flights"},
                    {"data": "Booking searches, fares and denied bookings", "why": "Shows travellers who did not fly"},
                    {"data": "Traffic shifted to nearby airports", "why": "Separates lost from diverted trips"},
                ])),
    ]
    if facts:
        sections.append(facts)
    limitations = [
        "Scheduled minus flown is a measure of service that did not operate. It is not a count of travellers "
        "turned away, and it misses flights that were never scheduled because capacity was short.",
        f"Foreign airlines report no scheduled departures, so their {foreign:,} departures flown are left out of "
        "the shortfall." if foreign else "Only US airlines report scheduled departures.",
        "The air traffic system category includes non-extreme weather, runway capacity and traffic volume; it "
        "cannot be split further from these records.",
        "Delay causes are reported by airlines and describe flights that operated.",
    ]
    if not facts:
        limitations.append(f"No runway or terminal capacity figures for {a.code} have been verified, so a "
                           "capacity gap cannot be calculated.")

    evidence = [e for src in ("BTS_T100", "BTS_ONTIME", "FAA_TAF")
                for e in repo.evidence(snapshot_id, src, a.state, start, end_exclusive)]
    return ToolResult(
        tool="demand", status="partial", title=f"Demand and service shortfall at {a.code}, {period}",
        summary=_summary(a, period, sched, flown, shortfall.value, share.value, occupancy.value, peak, causes,
                         total_minutes),
        scope=ScopeView(airports=[a.code], start=start, end_exclusive=end_exclusive, direction="outbound",
                        service="Scheduled passenger service; delay records of US reporting airlines"),
        metrics=metrics,
        table=Table(rows=[{
            "month": month_label(t.month), "scheduled": t.us_scheduled, "flown": t.us_performed,
            "shortfall": t.us_scheduled - t.us_performed, "passengers": t.passengers,
            "occupancy": cell(Decimal(t.passengers) / t.seats) if t.seats else None} for t in months],
            columns=[Column(key="month", label="Month", kind="text"),
                     Column(key="scheduled", label="Scheduled departures (US airlines)", kind="count"),
                     Column(key="flown", label="Departures flown (US airlines)", kind="count"),
                     Column(key="shortfall", label="Not flown", kind="count"),
                     Column(key="passengers", label="Departing passengers (all airlines)", kind="count"),
                     Column(key="occupancy", label="Seats filled", kind="percent")]),
        chart=ChartSpec(type="line", title="Seats filled by month", x="month", y=["occupancy"], kind="percent"),
        sections=sections,
        assumptions=["Passenger service means scheduled flights with seats; cargo is excluded.",
                     "Scheduled and flown departures come from the same US airline reports."],
        limitations=limitations, evidence=dedupe(evidence + fact_evidence))


def _summary(a, period, sched, flown, gap, share, occupancy, peak, causes, total) -> str:
    when = f"From {period}" if " to " in period else f"In {period}"
    if not sched:
        text = f"{when}, no scheduled passenger departures were reported for {name(a)}."
    else:
        text = (f"{when}, US airlines flew {flown:,} of {sched:,} scheduled passenger departures from {name(a)}, "
                + (f"{abs(gap):,} {'fewer' if gap > 0 else 'more'} than scheduled ({percent(abs(share))})." if gap
                   else "as many as scheduled."))
    if occupancy is not None:
        text += f" Departing flights had {percent(occupancy)} of seats filled"
        if peak and peak.seats:
            text += f", up to {percent(Decimal(peak.passengers) / peak.seats)} in {MONTHS[peak.month.month - 1]}"
        text += "."
    if total:
        top = sorted(causes.items(), key=lambda x: -x[1])[:3]
        text += (" Arrival delays were mostly attributed to " +
                 ", ".join(f"{SHORT[k]} ({percent(Decimal(v) / total)})" for k, v in top) + ".")
    return text + (" These records show service that was planned but not flown. They cannot measure demand "
                   "that was never booked or scheduled, so unmet (latent) demand cannot be estimated from public "
                   "data.")
