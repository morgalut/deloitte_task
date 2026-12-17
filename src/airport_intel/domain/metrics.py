"""Pure KPI arithmetic: aggregate counts first, divide second, never turn missing into zero."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from .contracts import MetricValue

Number = int | Decimal | None
Movement = Literal["departure", "arrival"]


@dataclass(frozen=True)
class DelayTotals:
    """Sums over eligible flights only: completed, not diverted, with a valid 15-minute delay flag."""

    eligible: int
    delayed: int  # 15 minutes late or more
    late_minutes: Decimal | None  # over all eligible flights, early ones counted as 0
    delayed_minutes: Decimal | None  # over the delayed flights only


def ratio(metric_id: str, numerator: Number, denominator: Number, *, unit: str = "fraction",
          caveats: list[str] | None = None, evidence_ids: list[str] | None = None) -> MetricValue:
    notes = list(caveats or [])
    num = None if numerator is None else Decimal(numerator)
    den = None if denominator is None else Decimal(denominator)
    if num is None or den is None:
        value, reason = None, "Not reported in the selected data."
    elif den == 0:
        value, reason = None, "Denominator is zero for this scope."
    else:
        value, reason = num / den, None
    if reason:
        notes.append(reason)
    return MetricValue(metric_id=metric_id, value=value, unit=unit, numerator=num, denominator=den,
                       state="missing" if value is None else "observed",
                       evidence_ids=evidence_ids or [], caveats=notes)


def count(metric_id: str, value: Number, unit: str, *, caveats: list[str] | None = None,
          evidence_ids: list[str] | None = None) -> MetricValue:
    return MetricValue(metric_id=metric_id, value=None if value is None else Decimal(value), unit=unit,
                       state="missing" if value is None else "observed",
                       evidence_ids=evidence_ids or [], caveats=caveats or [])


def growth(metric_id: str, current: Number, prior: Number, **kw) -> MetricValue:
    """(current - prior) / prior; null when the base is zero or missing."""
    if current is None or prior is None:
        return ratio(metric_id, None, prior, **kw)
    return ratio(metric_id, Decimal(current) - Decimal(prior), prior, **kw)
