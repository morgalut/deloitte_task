"""FAA TAF growth is a forecast, not an observed value, and is shown as a percentage per year."""
import json
import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

from airport_intel.agent.prompts import composer_prompt
from airport_intel.application.demand_analysis import FORECAST_YEARS, analyze_demand
from airport_intel.domain.airport import Airport

SFO = Airport(airport_id=1, code="SFO", name="San Francisco International", city="San Francisco", state="CA")


class StubRepo:
    def __init__(self, forecast: dict):
        self.forecast = forecast

    def get_airport(self, code):
        return SFO if code == "SFO" else None

    def covered_months(self, *args):
        return 12

    def monthly_traffic(self, *args):
        return []

    def punctuality(self, *args):
        return {}

    def official_enplanements(self, snapshot_id, codes, years):
        return self.forecast

    def delay_minutes_by_cause(self, *args):
        return {}

    def cancellations_by_reason(self, *args):
        return {}

    def verified_facts(self, code):
        return []

    def evidence(self, *args):
        return []


def demand(forecast: dict):
    return analyze_demand(StubRepo(forecast), snapshot_id=uuid4(), airport_code="SFO",
                          start=date(2025, 1, 1), end_exclusive=date(2026, 1, 1))


def growth_metric(result):
    return next(m for m in result.metrics if m.metric_id == "faa_forecast_growth")


def test_faa_growth_is_a_forecast_in_fraction_per_year():
    base = 1_000_000
    later = round(base * 1.037 ** FORECAST_YEARS)
    m = growth_metric(demand({("SFO", 2025): base, ("SFO", 2025 + FORECAST_YEARS): later}))
    assert m.state == "forecast"
    assert m.unit == "fraction per year"
    assert abs(m.value - Decimal("0.037")) < Decimal("0.0001")


def test_missing_faa_growth_stays_missing():
    m = growth_metric(demand({}))
    assert m.value is None and m.state == "missing"


def test_composer_shows_growth_rate_as_percent_per_year():
    base = 1_000_000
    result = demand({("SFO", 2025): base, ("SFO", 2025 + FORECAST_YEARS): round(base * 1.037 ** FORECAST_YEARS)})
    facts = json.loads(re.search(r"<facts>(.*)</facts>", composer_prompt(result), re.S).group(1))
    entry = next(x for x in facts["metrics"] if x["label"] == "FAA forecast passenger growth per year")
    assert entry == {"label": "FAA forecast passenger growth per year", "state": "forecast",
                     "value": "3.70%", "unit": "per year"}
