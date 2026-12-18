from datetime import date
from decimal import Decimal

import pytest

from airport_intel.agent.grounding import unsupported_claims
from airport_intel.agent.prompts import composer_prompt
from airport_intel.domain.answer import Column, ResultMetric, ScopeView, Table, ToolResult


@pytest.fixture
def result() -> ToolResult:
    return ToolResult(
        tool="long_haul", status="ok", title="Long-haul departures from ANC, 2025",
        summary="In 2025, 2.8% of scheduled passenger departures from ANC were long-haul.",
        scope=ScopeView(airports=["ANC"], start=date(2025, 1, 1), end_exclusive=date(2026, 1, 1),
                        direction="outbound", service="all", parameters={"threshold_miles": 3000}),
        metrics=[ResultMetric(metric_id="long_haul_share_scheduled_pax", label="Long-haul share: passenger",
                              value=Decimal("0.0277"), unit="fraction", numerator=Decimal(999),
                              denominator=Decimal(36053), state="observed")],
        table=Table(columns=[Column(key="share", label="Share", kind="percent"),
                             Column(key="share_2500", label="Share at 2,500+ mi", kind="percent")],
                    rows=[{"share": 0.0277, "share_2500": 0.1014}]),
        assumptions=["Long-haul means at least 3,000 statute miles."], limitations=[], evidence=[])


@pytest.mark.parametrize("text", [
    "The share for cargo is 48.13%.",  # invented figure
    "The share is 2.77%.",  # even a correct figure: figures come only from the summary
    "Long-haul flights are nearly half of all departures.",
    "Cargo makes up most of the long-haul traffic.",
    "Passenger flights are twice as likely to be short-haul.",
    "Long-haul flying is rare because of fuel costs.",
    "The share fell compared with last year.",
    "Delays at ANC were 12% of flights.",
    "Data from up to twelve months is included.",  # number word
    "The share covers three quarters of departures.",
    "Departures doubled over the period.",
    "About one percent of flights are long-haul.",
    "Delays rose over the period.",
    "Passenger numbers grew while cargo declined.",
    "Departures dropped sharply after the storm.",
    "ANC had the highest share in the region.",
    "Cargo flights are the majority of long-haul departures.",
    "Delays were high because of weather.",
    "The share is driven by cargo hubs.",
    "Low demand led to cancellations.",
    "Most flights from ANC are short-haul.",
    "The share at ANC is higher than the national figure.",  # comparison naming a result airport
    "ANC handles more cargo than passenger traffic.",
])
def test_figures_comparisons_and_causes_are_rejected(text, result):
    assert unsupported_claims(text, result)


@pytest.mark.parametrize("text", [
    "The figure counts scheduled passenger departures by the length of each nonstop leg, and cargo "
    "and charter services are shown separately in the table.",
    "Delay records come from larger airlines than the regional carriers that serve some airports.",
    "The previous year's data is used for growth, so new routes appear only once a full year exists.",
    "Prior data is used where the latest month is not yet published.",
    "A higher share means more of the departures are long-haul; less frequent routes count the same "
    "as busy ones.",
    "Departures are counted by the departing airport, and flights that were cancelled or diverted are "
    "not counted as flown.",
    "Coverage is incomplete for carriers that do not report delays, so the result covers reported "
    "flights only.",
    "Codeshare flights are not double-counted, and up and down legs are counted separately.",
    "Distances use the most recent route data, and at least the selected services are included.",
    "The figure reflects scheduled departures only, not the seats sold.",
    "Passenger growth compares each airport with its own data for the same months, and the best "
    "available source is used for each measure.",
    "The percentage counts departures with a known distance.",
])
def test_plain_explanations_are_accepted(text, result):
    assert unsupported_claims(text, result) == []


def test_comparative_wording_is_rejected_only_when_it_names_a_ranked_airport(result):
    result.scope.airports = ["BOS", "PVD"]
    result.table = Table(columns=[Column(key="airport", label="Airport", kind="text"),
                                  Column(key="name", label="Name", kind="text"),
                                  Column(key="score", label="Score", kind="number")],
                         rows=[{"airport": "BOS", "name": "Boston Logan", "score": 1.0},
                               {"airport": "PVD", "name": "Providence", "score": 0.5}])
    ranking_text = ("The score combines passenger volume, growth and seats filled, and delay data come from "
                    "larger airlines than the regional carriers that serve some airports.")
    assert unsupported_claims(ranking_text, result) == []
    assert unsupported_claims("Boston Logan scores better than Providence.", result)
    assert unsupported_claims("PVD is ahead on seats filled.", result)
    # Naming an airport is fine when nothing is compared.
    assert unsupported_claims("BOS and PVD are scored with the same weights.", result) == []


def test_composer_sees_no_other_cutoffs_and_no_question(result):
    prompt = composer_prompt(result)
    assert "Share at 2,500" not in prompt and "10.14%" not in prompt
    assert "2.77%" in prompt
