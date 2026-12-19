"""Shape of every result and answer. The frontend types in frontend/src/types.ts mirror this file."""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field

from .contracts import Contract, Direction, Evidence, MetricValue

Cell = str | int | float | None


class ResultMetric(MetricValue):
    label: str


class Column(Contract):
    key: str
    label: str
    kind: Literal["text", "count", "percent", "number"]  # percent cells are fractions in [0, 1]


class Table(Contract):
    columns: list[Column]
    rows: list[dict[str, Cell]]


class ChartSpec(Contract):
    type: Literal["bar", "line"]
    title: str
    x: str  # key of a table column
    y: list[str]  # keys of table columns
    kind: Literal["count", "percent", "number"]


class Section(Contract):
    """A further table below the main one, e.g. a second ranking or sourced facts. Never merged with it."""

    title: str
    note: str | None = None
    table: Table


class ScopeView(Contract):
    airports: list[str]
    start: date
    end_exclusive: date
    direction: Direction
    service: str
    parameters: dict[str, Cell] = Field(default_factory=dict)  # e.g. {"threshold_miles": 3000}


class ToolResult(Contract):
    tool: Literal["long_haul", "compare", "rank", "demand", "forecast", "query"]
    status: Literal["ok", "partial", "insufficient_data"]
    title: str
    summary: str  # deterministic sentence(s), always safe to show without the model
    scope: ScopeView
    metrics: list[ResultMetric]
    table: Table
    chart: ChartSpec | None = None
    sections: list[Section] = Field(default_factory=list)
    assumptions: list[str]
    limitations: list[str]
    evidence: list[Evidence]


class Answer(Contract):
    run_id: str
    session_id: str
    snapshot_id: str | None
    status: Literal["ok", "partial", "insufficient_data", "clarification", "unsupported", "error"]
    text: str
    # "model": result.summary followed by 1-2 explanatory sentences from the LLM, checked to contain no
    # figures, comparisons or causal claims. "deterministic": text is result.summary or a fixed message.
    text_source: Literal["model", "deterministic"]
    notes: list[str] = Field(default_factory=list)  # e.g. "AI wording unavailable: no Gemini key"
    result: ToolResult | None = None
