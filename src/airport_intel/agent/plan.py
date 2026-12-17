"""What the planner may return, and how a spoken airport name becomes a known airport."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from airport_intel.domain.airport import Airport
from airport_intel.domain.contracts import Contract

DEFAULT_YEAR, DEFAULT_THRESHOLD = 2025, 3000
MIN_YEAR, MAX_YEAR = 1990, 2100
MAX_THRESHOLD = 12_000


class Plan(Contract):
    """Ranges are checked after planning, so an out-of-range request gets an explanation, not a failure."""

    intent: Literal["long_haul", "unsupported", "clarification"]
    planned_topic: Literal["compare", "rank", "demand"] | None = Field(
        default=None, description="Only with intent 'unsupported': the announced analysis it belongs to.")
    airport: str | None = Field(
        default=None, max_length=80,
        description="Airport code or name in the user's own words, or from the previous plan.")
    year: int = Field(default=DEFAULT_YEAR, description="Calendar year.")
    threshold_miles: int = Field(default=DEFAULT_THRESHOLD, description="Long-haul cut-off, statute miles.")
    clarification_question: str | None = Field(
        default=None, max_length=300, description="Only with intent 'clarification'.")


GENERIC = {"airport", "airports", "the", "of", "in", "at"}
# "LA" could mean the whole metro area. The main airport is used and the answer says so.
ALIASES = {"la": "LAX"}
STATES = {"CT": "connecticut", "MA": "massachusetts", "ME": "maine", "NH": "new hampshire",
          "RI": "rhode island", "VT": "vermont", "AK": "alaska", "CA": "california"}


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", s.lower().replace("'", "").replace("’", "")))


def resolve_airport(query: str, airports: list[Airport]) -> list[Airport]:
    """All airports the words can mean; the caller asks when there is more than one."""
    by_code = {a.code: a for a in airports}
    q = query.strip()
    words = _words(q) - GENERIC
    if hit := by_code.get(ALIASES.get(" ".join(words), q.upper())):
        return [hit]
    # "Anchorage (ANC)": a code written in capitals next to the name.
    codes = {c for c in re.findall(r"\b[A-Z0-9]{3}\b", q) if c in by_code}
    if len(codes) == 1 and q != q.upper():
        return [by_code[codes.pop()]]
    if not words:
        return []
    found = [a for a in airports
             if words <= _words(f"{a.code} {a.name} {a.city} {a.state} {STATES.get(a.state, '')}")]

    # Narrow step by step: the city itself before a neighbour named after it, then its international airport.
    in_city = [a for a in found if _words(a.city) <= words]
    found = in_city or found
    main = [a for a in found if "international" in _words(a.name)]
    return main if len(main) == 1 else found
