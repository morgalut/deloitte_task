"""What the endpoint files share: the services object, request bodies and the run JSON shape."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import Field, StringConstraints

from airport_intel.agent.plan import (
    DEFAULT_HORIZON,
    DEFAULT_REGION,
    DEFAULT_THRESHOLD,
    DEFAULT_YEAR,
    MAX_AIRPORTS,
    MAX_HORIZON,
    Plan,
)
from airport_intel.application.query import QueryChoice
from airport_intel.bootstrap import Services
from airport_intel.domain.contracts import Contract
from airport_intel.domain.investment import Investment

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]*$")]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80, pattern=r"^[^\x00]*$")]
Year = Annotated[int, Field(ge=1990, le=2100)]


def services(request: Request) -> Services:
    return request.app.state.services


class LongHaulArgs(Contract):
    airport: Code
    year: Year = DEFAULT_YEAR
    threshold_miles: int = Field(default=DEFAULT_THRESHOLD, ge=1, le=12_000)


class CompareArgs(Contract):
    airports: list[Code] = Field(min_length=2, max_length=MAX_AIRPORTS)
    year: Year = DEFAULT_YEAR


class RankArgs(Contract):
    region: Annotated[str, StringConstraints(max_length=60)] = DEFAULT_REGION
    year: Year = DEFAULT_YEAR
    investment: Investment | None = None


class DemandArgs(Contract):
    airport: Code
    year: Year = DEFAULT_YEAR


class ForecastArgs(Contract):
    airport: Code
    horizon: int = Field(default=DEFAULT_HORIZON, ge=1, le=MAX_HORIZON)


class QueryArgs(QueryChoice):
    """What the table shows, plus where and when. Airports or a region, not both; neither means every airport."""

    airports: list[Code] = Field(default_factory=list, max_length=MAX_AIRPORTS)
    region: Annotated[str, StringConstraints(max_length=60)] | None = None
    year: Year = DEFAULT_YEAR
    start_month: int = Field(default=1, ge=1, le=12)
    end_month: int = Field(default=12, ge=1, le=12)


class LongHaulRequest(Contract):
    tool: Literal["long_haul"]
    args: LongHaulArgs


class CompareRequest(Contract):
    tool: Literal["compare"]
    args: CompareArgs


class RankRequest(Contract):
    tool: Literal["rank"]
    args: RankArgs


class DemandRequest(Contract):
    tool: Literal["demand"]
    args: DemandArgs


class ForecastRequest(Contract):
    tool: Literal["forecast"]
    args: ForecastArgs


class QueryRequest(Contract):
    tool: Literal["query"]
    args: QueryArgs


ToolRequest = Annotated[LongHaulRequest | CompareRequest | RankRequest | DemandRequest | ForecastRequest
                        | QueryRequest, Field(discriminator="tool")]


def plan_of(request: ToolRequest) -> Plan:
    """A tool request becomes the same plan the model would produce, so it takes the same checked path."""
    args = request.args.model_dump()
    airports = args.pop("airports", None) or ([args.pop("airport")] if "airport" in args else [])
    if "horizon" in args:
        args["horizon_months"] = args.pop("horizon")
    if request.tool == "query":
        args["query"] = {k: args.pop(k) for k in QueryChoice.model_fields}
    return Plan(intent=request.tool, airports=[a.upper() if len(a) <= 4 else a for a in airports], **args)


class RunRequest(Contract):
    message: Annotated[Text, StringConstraints(max_length=2000)]
    idempotency_key: Annotated[Text, StringConstraints(max_length=200)] | None = None
    tool_request: ToolRequest | None = None


def run_view(row: dict | None) -> dict:
    if row is None:
        raise HTTPException(404, "Run not found")
    return {**row, "run_id": str(row["run_id"]), "session_id": str(row["session_id"])}


def require_session(svc: Services, session_id: UUID) -> None:
    if not svc.store.session_exists(session_id):
        raise HTTPException(404, "Session not found")
