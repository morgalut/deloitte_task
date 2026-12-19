"""How large a project the airport fees of additional passengers could repay. A scenario, not a profit estimate.

Additional passengers are the FAA forecast for a year minus the base year. Their fees are discounted to today:
    extra(year)  = max(0, forecast(year) - forecast(base)) * share of growth
    project size = sum over years 1..N of extra(year) * fee / (1 + interest)^year
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field

from .contracts import Contract

VERSION = "fee-v1"
# 49 USC 40117(b)(1): at most $4.50 per boarding passenger.
MAX_FEE = 4.5
# Low, middle and high case: this many times the chosen share of the forecast growth.
CASES = {"low": Decimal("0.5"), "middle": Decimal(1), "high": Decimal("1.5")}


class Investment(Contract):
    """Ranges are checked by `problem`, so a wrong value is explained to the user, not a parse failure."""

    fee_usd: float = Field(default=MAX_FEE, description=f"Fee per boarding passenger, US dollars, up to {MAX_FEE}.")
    years: int = Field(default=20, description="Years of fees that repay the project, 5-30.")
    interest_percent: float = Field(default=5, description="Interest rate per year in percent, 0-15.")
    growth_percent: float = Field(default=100, description="Share of the FAA forecast growth that happens, in "
                                                           "percent, 10-150.")

    def problem(self) -> str | None:
        if not 0 < self.fee_usd <= MAX_FEE:
            return f"Please give a fee above $0 and up to ${MAX_FEE:.2f} per passenger, the legal maximum."
        if not 5 <= self.years <= 30:
            return "Please give a repayment period between 5 and 30 years."
        if not 0 <= self.interest_percent <= 15:
            return "Please give an interest rate between 0% and 15%."
        if not 10 <= self.growth_percent <= 150:
            return "Please give a share of the forecast growth between 10% and 150%."
        return None


@dataclass(frozen=True)
class Repayable:
    extra_passengers: Decimal  # middle case, last year
    amounts: dict[str, Decimal]  # case -> US dollars
    per_passenger: Decimal | None  # middle case per base-year passenger


def repayable(forecast: Mapping[int, int], base_year: int, inputs: Investment) -> Repayable | None:
    """None when the forecast lacks the base year or any later year: a gap is never counted as zero passengers."""
    years = range(base_year + 1, base_year + inputs.years + 1)
    if base_year not in forecast or any(y not in forecast for y in years):
        return None
    base, fee = forecast[base_year], Decimal(str(inputs.fee_usd))
    share, rate = (Decimal(str(p)) / 100 for p in (inputs.growth_percent, inputs.interest_percent))
    extra = {y: max(0, forecast[y] - base) * share for y in years}
    amount = sum((extra[y] * fee / (1 + rate) ** (y - base_year) for y in years), Decimal(0))
    return Repayable(extra[years[-1]], {case: amount * factor for case, factor in CASES.items()},
                     amount / base if base else None)
