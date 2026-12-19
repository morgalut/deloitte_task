"""Maps a checked plan to its calculation. Adding an analysis means one function and one entry in TOOLS."""
from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from airport_intel.agent.plan import DEFAULT_REGION, Plan
from airport_intel.application.long_haul import calculate_long_haul
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.domain.answer import ToolResult
from airport_intel.domain.errors import AnalysisError


def _long_haul(repo: AnalyticsRepository, snapshot_id: UUID, plan: Plan) -> ToolResult:
    start, end = plan.period()
    return calculate_long_haul(repo, snapshot_id=snapshot_id, airport_code=plan.airports[0], start=start,
                               end_exclusive=end, threshold_miles=plan.threshold_miles)


def _compare(repo: AnalyticsRepository, snapshot_id: UUID, plan: Plan) -> ToolResult:
    from airport_intel.application.compare_airports import compare_airports

    start, end = plan.period()
    return compare_airports(repo, snapshot_id=snapshot_id, airport_codes=plan.airports, start=start,
                            end_exclusive=end)


def _rank(repo: AnalyticsRepository, snapshot_id: UUID, plan: Plan) -> ToolResult:
    from airport_intel.application.rank_airports import rank_airports

    return rank_airports(repo, snapshot_id=snapshot_id, region=plan.region or DEFAULT_REGION, year=plan.year,
                         investment=plan.investment)


def _demand(repo: AnalyticsRepository, snapshot_id: UUID, plan: Plan) -> ToolResult:
    from airport_intel.application.demand_analysis import analyze_demand

    start, end = plan.period()
    return analyze_demand(repo, snapshot_id=snapshot_id, airport_code=plan.airports[0], start=start,
                          end_exclusive=end)


def _forecast(repo: AnalyticsRepository, snapshot_id: UUID, plan: Plan) -> ToolResult:
    """Reads the published forecast; no model is fitted while answering."""
    from airport_intel.agent.plan import DEFAULT_YEAR, MAX_HORIZON
    from airport_intel.application.forecast_view import forecast_view

    if not 1 <= plan.horizon_months <= MAX_HORIZON:
        raise AnalysisError(f"Forecasts cover 1 to {MAX_HORIZON} months ahead. Longer-term planning should use "
                            "the FAA Terminal Area Forecast.")
    # The default year in full means that no period was named.
    default = (plan.year, plan.start_month, plan.end_month) == (DEFAULT_YEAR, 1, 12)
    return forecast_view(repo, snapshot_id, plan.airports[0], plan.horizon_months,
                         None if default else plan.period())


def _query(repo: AnalyticsRepository, snapshot_id: UUID, plan: Plan) -> ToolResult:
    from airport_intel.application.query import query_table

    if plan.query is None:
        raise AnalysisError("This plan does not say what the table should show.")
    start, end = plan.period()
    return query_table(repo, snapshot_id=snapshot_id, choice=plan.query, airport_codes=plan.airports,
                       region=plan.region, start=start, end_exclusive=end)


TOOLS: dict[str, Callable[[AnalyticsRepository, UUID, Plan], ToolResult]] = {
    "long_haul": _long_haul, "compare": _compare, "rank": _rank, "demand": _demand, "forecast": _forecast,
    "query": _query,
}
OPTIONAL_MODULES = {
    "compare": "airport_intel.application.compare_airports",
    "rank": "airport_intel.application.rank_airports",
    "demand": "airport_intel.application.demand_analysis",
}


def run_tool(repo: AnalyticsRepository, snapshot_id: UUID, plan: Plan) -> ToolResult:
    tool = TOOLS.get(plan.intent)
    if tool is None:
        raise AnalysisError("This plan does not select an available analysis.")
    if plan.intent in ("long_haul", "demand", "forecast") and len(plan.airports) != 1:
        raise AnalysisError("This analysis requires exactly one airport.")
    if plan.intent == "compare" and len(plan.airports) < 2:
        raise AnalysisError("An airport comparison requires at least two airports.")
    try:
        return tool(repo, snapshot_id, plan)
    except ModuleNotFoundError as e:
        if not e.name or e.name != OPTIONAL_MODULES.get(plan.intent):
            raise
        raise AnalysisError("This analysis is not available yet.") from e
