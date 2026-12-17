"""Screening policies. Thresholds and weights are engineering assumptions, fixed in advance and versioned."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal


@dataclass(frozen=True)
class Indicator:
    key: str
    label: str
    weight: Decimal
    low: Decimal  # scores 0 at or below
    high: Decimal  # scores 100 at or above

    def normalize(self, value: Decimal) -> Decimal:
        return 100 * min(max((value - self.low) / (self.high - self.low), Decimal(0)), Decimal(1))


@dataclass(frozen=True)
class Policy:
    version: str
    indicators: tuple[Indicator, ...]

    def __post_init__(self):
        if sum(i.weight for i in self.indicators) != 1:
            raise ValueError("weights must add up to 1")

    def contributions(self, values: Mapping[str, Decimal | None]) -> dict[str, Decimal] | None:
        """Points per indicator, or None when any input is missing: weights are never redistributed."""
        if any(values.get(i.key) is None for i in self.indicators):
            return None
        return {i.key: i.weight * i.normalize(values[i.key]) for i in self.indicators}

    def emphasising(self, key: str) -> Policy:
        """The same policy with one weight doubled and the rest scaled down, for sensitivity checks."""
        doubled = next(i.weight for i in self.indicators if i.key == key) * 2
        rest = 1 - doubled / 2
        return replace(self, version=f"{self.version}+{key}", indicators=tuple(
            replace(i, weight=doubled if i.key == key else i.weight * (1 - doubled) / rest)
            for i in self.indicators)) if doubled < 1 else self


def _i(key, label, weight, low, high) -> Indicator:
    return Indicator(key, label, Decimal(weight), Decimal(low), Decimal(high))


SCREEN_V1 = Policy("screen-v1", (
    _i("growth", "Passenger growth", "0.25", "0", "0.15"),
    _i("occupancy", "Seats filled", "0.25", "0.70", "0.95"),
    _i("forecast", "FAA forecast growth per year", "0.25", "0", "0.06"),
    _i("delay", "Departures delayed 15+ min", "0.25", "0.10", "0.35"),
))
SCREEN_V1_REDUCED = Policy("screen-v1-reduced", (
    _i("growth", "Passenger growth", "0.50", "0", "0.15"),
    _i("occupancy", "Seats filled", "0.50", "0.70", "0.95"),
))


def rank(policy: Policy, candidates: Mapping[int, Mapping[str, Decimal | None]]) -> list[tuple[int, Decimal]]:
    """(airport_id, score), best first; ties go to the lower airport_id. Unscorable ones are left out."""
    scored = [(aid, sum(c.values())) for aid, v in candidates.items()
              if (c := policy.contributions(v)) is not None]
    return sorted(scored, key=lambda x: (-x[1], x[0]))
