"""Traffic and punctuality KPIs on already aggregated counts (design section 6)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from airport_intel.domain.contracts import MetricValue
from airport_intel.domain.metrics import Number, count, ratio

Movement = Literal["departure", "arrival"]


@dataclass(frozen=True)
class DelayTotals:
    """Sums over eligible flights only: completed, not diverted, with a valid 15-minute delay flag."""

    eligible: int
    delayed: int  # 15 minutes late or more
    late_minutes: Decimal | None  # over all eligible flights, early ones counted as 0
    delayed_minutes: Decimal | None  # over the delayed flights only


def seat_occupancy(passengers: Number, seats: Number, **kw) -> MetricValue:
    return ratio("seat_occupancy", passengers, seats, **kw)


def scheduled_shortfall(scheduled: Number, performed: Number, *,
                        evidence_ids: list[str] | None = None) -> MetricValue:
    """Scheduled minus performed, signed. A proxy: it is not the number of cancelled flights."""
    if scheduled is None or performed is None:
        return count("scheduled_shortfall", None, "departures", evidence_ids=evidence_ids,
                     caveats=["Not reported in the selected data."])
    caveats = [f"Scheduled {scheduled:,}, performed {performed:,}; not a count of cancelled flights."]
    if performed > scheduled:
        caveats.append("Negative: more departures were performed than scheduled.")
    return count("scheduled_shortfall", scheduled - performed, "departures", caveats=caveats,
                 evidence_ids=evidence_ids)


def cancellation_rate(cancelled: Number, reported: Number, **kw) -> MetricValue:
    """Both counts come from the same On-Time records; `reported` includes the cancelled flights."""
    return ratio("cancellation_rate", cancelled, reported, **kw)


def delay_rate(movement: Movement, t: DelayTotals, **kw) -> MetricValue:
    return ratio(f"{movement}_delay_rate", t.delayed, t.eligible, **kw)


def mean_delay(movement: Movement, t: DelayTotals, **kw) -> MetricValue:
    """Average lateness over every eligible flight."""
    return ratio(f"{movement}_mean_delay", t.late_minutes, t.eligible, unit="minutes", **kw)


def mean_delay_when_delayed(movement: Movement, t: DelayTotals, **kw) -> MetricValue:
    """Average lateness of the delayed flights; not comparable with mean_delay."""
    return ratio(f"{movement}_mean_delay_when_delayed", t.delayed_minutes, t.delayed, unit="minutes", **kw)
