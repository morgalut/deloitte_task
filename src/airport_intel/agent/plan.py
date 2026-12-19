"""What the planner may return, and how a spoken airport name becomes a known airport."""
from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from airport_intel.application.query import QueryChoice
from airport_intel.domain.airport import STATE_NAMES, Airport
from airport_intel.domain.contracts import Contract
from airport_intel.domain.investment import Investment

DEFAULT_YEAR, DEFAULT_THRESHOLD = 2025, 3000
MIN_YEAR, MAX_YEAR = 1990, 2100
MAX_THRESHOLD = 12_000


MAX_AIRPORTS = 6
DEFAULT_HORIZON, MAX_HORIZON = 12, 12  # forecast months; longer horizons are refused
DEFAULT_REGION = "New England"


class Plan(Contract):
    """Ranges are checked after planning, so an out-of-range request gets an explanation, not a failure."""

    intent: Literal["long_haul", "compare", "rank", "demand", "forecast", "query", "clarification",
                    "unsupported"]
    airports: list[Annotated[str, Field(max_length=80)]] = Field(
        default_factory=list, max_length=MAX_AIRPORTS,
        description="Airport codes or names in the user's own words, or from the previous plan.")
    region: str | None = Field(default=None, max_length=60, description="Only with intent 'rank' or 'query'.")
    year: int = Field(default=DEFAULT_YEAR, description="Calendar year.")
    start_month: int = Field(default=1, description="First month of the period, 1-12.")
    end_month: int = Field(default=12, description="Last month of the period, inclusive, 1-12.")
    threshold_miles: int = Field(default=DEFAULT_THRESHOLD, description="Long-haul cut-off, statute miles.")
    horizon_months: int = Field(default=DEFAULT_HORIZON, description="Only with intent 'forecast': months ahead, "
                                                                     f"1-{MAX_HORIZON}.")
    query: QueryChoice | None = Field(default=None, description="Only with intent 'query': what the table shows.")
    investment: Investment | None = Field(
        default=None, description="Only with intent 'rank', and only the assumptions the user states.")
    clarification_question: str | None = Field(
        default=None, max_length=300, description="Only with intent 'clarification'.")

    def period(self) -> tuple[date, date]:
        """Start and exclusive end. Only valid after the ranges were checked."""
        end = date(self.year + 1, 1, 1) if self.end_month == 12 else date(self.year, self.end_month + 1, 1)
        return date(self.year, self.start_month, 1), end


# The example questions of the page (frontend/src/questions.ts), so that they work while the model is unavailable.
EXAMPLES = {
    "What is the percentage of long haul flights out of Anchorage airport?": Plan(
        intent="long_haul", airports=["ANC"]),
    "Compare LA and Santa Ana airport congestion levels.": Plan(intent="compare", airports=["LAX", "SNA"]),
    "Which airports in New England are strong candidates for terminal expansion?": Plan(
        intent="rank", region=DEFAULT_REGION),
    "What is the unmet flight demand in SFO airport and why?": Plan(intent="demand", airports=["SFO"]),
    "Forecast SFO passengers for the next 12 months.": Plan(intent="forecast", airports=["SFO"]),
    "Which New England airports had the highest share of delayed departures?": Plan(
        intent="query", region=DEFAULT_REGION,
        query=QueryChoice(subject="delays", dimensions=["airport"], metrics=["delay_rate"])),
}


def example_plan(question: str) -> Plan | None:
    return EXAMPLES.get(question.strip())


GENERIC = {"airport", "airports", "the", "of", "in", "at"}
# "LA" could mean the whole metro area. The main airport is used and the answer says so.
ALIASES = {"la": "LAX"}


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
             if words <= _words(f"{a.code} {a.name} {a.city} {a.state} {STATE_NAMES.get(a.state, '')}")]

    # Narrow step by step: the city itself before a neighbour named after it, then its international airport.
    in_city = [a for a in found if _words(a.city) <= words]
    found = in_city or found
    main = [a for a in found if "international" in _words(a.name)]
    return main if len(main) == 1 else found


def assumed_aliases(question: str, codes: list[str]) -> list[str]:
    """Nicknames in the question that were read as one specific airport, also when the model expanded them."""
    q = question.replace(".", "")
    return [f"'{alias.upper()}' was taken to mean {code}; other airports in that area are not included."
            for alias, code in ALIASES.items()
            if code in codes and re.search(rf"\b{alias}\b", q, re.I)
            and not re.search(rf"\b{code}\b", q, re.I)]
