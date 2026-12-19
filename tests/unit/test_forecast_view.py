"""The forecast tool formats a stored forecast; it never fits a model (design 7.3)."""
from datetime import date
from uuid import UUID

import pytest

from airport_intel.agent.plan import Plan
from airport_intel.agent.tools import run_tool
from airport_intel.application.forecast_view import MEASURE, forecast_view
from airport_intel.domain.airport import Airport
from airport_intel.domain.answer import ToolResult
from airport_intel.domain.contracts import Evidence
from airport_intel.domain.errors import AnalysisError, PeriodNotCovered, UnknownAirport
from airport_intel.presentation.api.deps import ForecastRequest, plan_of

SID = UUID(int=1)


def month(i: int) -> date:  # i = 0 is Jan 2024
    return date(2024 + i // 12, i % 12 + 1, 1)


HISTORY = [(month(i), 2_000_000 + 10_000 * i) for i in range(32)]  # Jan 2024 .. Aug 2026


def stored(intervals: bool = True) -> dict:
    future = [month(32 + k) for k in range(12)]
    champ = [{"month": m, "value": 2_400_000.0 + k, "lower": 2_300_000.0 if intervals else None,
              "upper": 2_500_000.0 if intervals else None} for k, m in enumerate(future)]
    sn = [{"month": m, "value": 2_200_000.0, "lower": None, "upper": None} for m in future]
    metrics = {"wape_1": 0.035, "wape_12": 0.05, "bias": 0.026, "mase": 0.3, "folds": 44, "rejected": 0}
    return {"forecast_id": UUID(int=7), "snapshot_id": SID, "airport_code": "SFO", "measure": MEASURE,
            "champion_model_id": "SD", "train_start": date(2023, 9, 1), "train_end": date(2026, 8, 1),
            "horizon": 12, "created_at": "2026-12-18 10:00:00+00", "code_version": "forecasting-abc",
            "config": {"window": "rolling", "train_months": 36, "first_origin": "2023-01-01",
                       "last_origin": "2026-08-01", "origins": 44, "policy": "lowest WAPE"},
            "choice_reason": "SD chosen: lowest 12-step pooled WAPE.", "status": "published",
            "points": {"SD": champ, "SN": sn},
            "backtest": {"SN": {**metrics, "wape_12": 0.059}, "SD": metrics, "RCSN": {**metrics, "wape_12": 0.057}}}


class FakeRepo:
    def __init__(self, forecast: dict | None, history=HISTORY):
        self.forecast, self.history, self.asked = forecast, history, []

    def get_airport(self, code):
        return Airport(9, "SFO", "San Francisco International", "San Francisco", "CA") if code == "SFO" else None

    def monthly_passengers(self, snapshot_id, airport_code, activity="enplaned"):
        assert activity == "enplaned"
        return self.history

    def latest_forecast(self, snapshot_id, airport_code, measure):
        self.asked.append((snapshot_id, airport_code, measure))
        return self.forecast

    def evidence(self, *args):
        return [Evidence(id="DATASF_PAX:SFO", source_id="DATASF_PAX", title="t", source_url="https://x",
                         dataset_version="v", retrieved_at="now", locator="l")]


def test_published_forecast_shape():
    repo = FakeRepo(stored())
    r = forecast_view(repo, SID, "sfo", 12)
    assert repo.asked == [(SID, "SFO", MEASURE)]
    assert isinstance(r, ToolResult) and r.tool == "forecast" and r.status == "ok"
    assert r.scope.start == date(2026, 9, 1) and r.scope.end_exclusive == date(2027, 9, 1)
    assert len(r.table.rows) == 24 + 12
    assert r.table.rows[23]["actual"] == HISTORY[-1][1] and r.table.rows[23]["forecast"] is None
    first = r.table.rows[24]
    assert first == {"month": "Sep 2026", "actual": None, "forecast": 2_400_000, "lower": 2_300_000,
                     "upper": 2_500_000, "baseline": 2_200_000}
    assert r.chart and r.chart.type == "line" and r.chart.x == "month" and r.chart.y == ["actual", "forecast"]
    states = {m.metric_id: m.state for m in r.metrics}
    assert states["forecast_next_month"] == states["forecast_total"] == states["forecast_growth"] == "forecast"
    assert states["champion_wape_12"] == "estimated" and states["last_actual"] == "observed"
    titles = [s.title for s in r.sections]
    assert titles == ["Backtest comparison of every model", "How the champion was chosen"]
    comparison = r.sections[0].table.rows
    assert [row["role"] for row in comparison] == ["Champion", "Baseline", "Candidate"]
    assert {"wape_1", "wape_12", "bias", "folds"} <= set(comparison[0])
    assert any("not demand" in x for x in r.limitations)
    assert "SD" in r.summary and "served traffic" in r.summary
    ToolResult.model_validate_json(r.model_dump_json())  # JSON round trip


def test_horizon_limits_rows_and_missing_interval_drops_columns():
    r = forecast_view(FakeRepo(stored(intervals=False)), SID, "SFO", 3)
    assert len(r.table.rows) == 24 + 3
    assert {c.key for c in r.table.columns} == {"month", "actual", "forecast", "baseline"}
    assert r.scope.end_exclusive == date(2026, 12, 1)
    assert any("too few backtest errors" in a for a in r.assumptions)


def test_no_published_forecast_is_insufficient_data():
    r = forecast_view(FakeRepo(None), SID, "SFO", 12)
    assert r.status == "insufficient_data" and r.tool == "forecast"
    assert "scripts/forecast.py" in r.summary and r.table.rows == [] and r.chart is None
    assert r.scope.start == date(2026, 9, 1)


def test_airport_without_monthly_history_is_not_told_to_run_the_script():
    r = forecast_view(FakeRepo(None, history=[]), SID, "SFO", 12)
    assert r.status == "insufficient_data" and r.chart is None and r.limitations == []
    assert "script" not in r.summary and "monthly passenger counts" in r.summary and "FAA" in r.summary


def test_forecast_without_champion_is_insufficient_data():
    fc = stored() | {"champion_model_id": None}
    assert forecast_view(FakeRepo(fc), SID, "SFO", 12).status == "insufficient_data"


def test_unknown_airport():
    with pytest.raises(UnknownAirport):
        forecast_view(FakeRepo(None), SID, "XXX", 12)


def test_tool_request_becomes_forecast_plan():
    plan = plan_of(ForecastRequest.model_validate({"tool": "forecast", "args": {"airport": "sfo", "horizon": 6}}))
    assert plan.intent == "forecast" and plan.airports == ["SFO"] and plan.horizon_months == 6
    r = run_tool(FakeRepo(stored()), SID, plan)
    assert r.tool == "forecast" and len(r.table.rows) == 24 + 6


@pytest.mark.parametrize("horizon", [0, 13])
def test_horizon_out_of_range_is_explained(horizon):
    with pytest.raises(AnalysisError, match="1 to 12 months"):
        run_tool(FakeRepo(stored()), SID, Plan(intent="forecast", airports=["SFO"], horizon_months=horizon))
    with pytest.raises(ValueError):
        ForecastRequest.model_validate({"tool": "forecast", "args": {"airport": "SFO", "horizon": horizon}})


def ask(**plan) -> ToolResult:
    return run_tool(FakeRepo(stored()), SID, Plan(intent="forecast", airports=["SFO"], **plan))


def months_of(r: ToolResult) -> list[str]:
    return [row["month"] for row in r.table.rows if row["forecast"] is not None]


def test_only_the_requested_months_are_shown():
    r = ask(year=2027, start_month=2, end_month=4)
    assert months_of(r) == ["Feb 2027", "Mar 2027", "Apr 2027"] and r.scope.start == date(2027, 2, 1)
    assert not any("covered" in a for a in r.assumptions)


def test_a_partly_published_year_says_so():
    r = ask(year=2027)
    assert len(months_of(r)) == 8 and "Only part of 2027 is covered" in r.assumptions[0]


def test_a_year_without_a_published_forecast_is_refused():
    with pytest.raises(PeriodNotCovered, match="No forecast is published for 2028. Available: September 2026 to"):
        ask(year=2028)


def test_past_and_default_periods_show_the_months_ahead():
    assert len(months_of(ask())) == 12 and len(months_of(ask(horizon_months=3))) == 3
    r = ask(year=2024)
    assert len(months_of(r)) == 12 and "not 2024" in r.assumptions[0]


def test_a_falling_forecast_has_no_double_negative():
    fc = stored()
    for p in fc["points"]["SD"]:
        p["value"] = 1_000_000.0
    summary = forecast_view(FakeRepo(fc), SID, "SFO", 12).summary
    assert "% below the same months" in summary and "-" not in summary.split("below")[0]


def test_models_measured_on_other_months_are_marked():
    fc = stored()
    for mid, eligible in (("SN", True), ("SD", True), ("RCSN", False)):
        fc["backtest"][mid] = fc["backtest"][mid] | {"eligible": eligible, "windows_12": 33}
    rows = forecast_view(FakeRepo(fc), SID, "SFO", 12).sections[0].table.rows
    assert [(r["windows"], r["compared"]) for r in rows] == [(33, "Yes"), (33, "Yes"), (33, "No, other months")]
