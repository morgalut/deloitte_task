from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, TypedDict
from uuid import UUID

from airport_intel.agent.llm import BoundedLLM
from airport_intel.agent.plan import Plan
from airport_intel.application.ports import AnalyticsRepository
from airport_intel.domain.answer import Answer, ToolResult


class AgentState(TypedDict, total=False):
    run_id: str
    session_id: str
    question: str
    direct: bool  # the plan comes from a tool_request: no model is used at any step
    previous_plan: dict | None
    snapshot_id: UUID | None
    plan: Plan
    # What a follow-up question starts from. Neither set: the stored plan stays as it is.
    next_plan: dict | None
    forget_plan: bool
    result: ToolResult
    draft: str | None  # model wording that has not been checked yet
    rejected: list[str]  # unsupported parts of the first draft; its presence allows one repair
    notes: list[str]
    answer: Answer  # set by whichever node ends the run


class Emit(Protocol):
    def __call__(self, event_type: str, stage: str, status: str = "ok", *, duration_ms: int | None = None,
                 payload: dict[str, Any] | None = None) -> None: ...


@dataclass(frozen=True)
class RunContext:
    """Per-run collaborators, passed next to the state so the state stays plain data."""

    repo: AnalyticsRepository
    llm: BoundedLLM
    emit: Emit
