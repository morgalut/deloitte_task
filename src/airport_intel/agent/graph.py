"""The question-answering workflow: resolve -> plan -> scope -> calculate -> compose <-> check."""
from __future__ import annotations

import logging
import re
import time

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import Field

from airport_intel.agent import prompts
from airport_intel.agent.grounding import unsupported_claims
from airport_intel.agent.plan import (
    DEFAULT_REGION,
    MAX_THRESHOLD,
    MAX_YEAR,
    MIN_YEAR,
    Plan,
    assumed_aliases,
    example_plan,
    resolve_airport,
)
from airport_intel.agent.state import AgentState, RunContext
from airport_intel.agent.tools import run_tool
from airport_intel.application.ports import LLMError
from airport_intel.domain.answer import Answer, ToolResult
from airport_intel.domain.contracts import Contract
from airport_intel.domain.errors import AnalysisError, InvalidQuery, PeriodNotCovered, UnknownAirport

log = logging.getLogger(__name__)

OFFLINE = ("The AI service is unavailable right now, so a typed question cannot be interpreted. "
           "The example questions still work: they run the calculations directly.")
NOT_UNDERSTOOD = ("This question could not be turned into an analysis. Please rephrase it, or use one of the "
                  "example questions.")
UNSUPPORTED = ("This question is outside what the available data can answer. You can ask for the "
               "long-haul share of an airport, a comparison of airports, a ranking of the airports of New England, "
               "California, Alaska or all loaded states, "
               "the passenger demand at an airport, a passenger forecast for San Francisco (SFO), or a table of "
               "traffic, routes or delays by airport, state, month or destination.")
NO_DATA = "No data is loaded yet, so no question can be answered."


class Draft(Contract):
    text: str = Field(min_length=20, max_length=600, description="The explanation, 1 or 2 sentences.")


type Context = Runtime[RunContext]


def _answer(state: AgentState, status: str, text: str, *, source: str = "deterministic",
            result: ToolResult | None = None, notes: list[str] | None = None) -> dict:
    snapshot = state.get("snapshot_id")
    return {"answer": Answer(run_id=state["run_id"], session_id=state["session_id"],
                             snapshot_id=str(snapshot) if snapshot else None, status=status, text=text,
                             text_source=source, notes=notes or [], result=result)}


def _ask(state: AgentState, plan: Plan, question: str) -> dict:
    """Ends the run with a question; the plan is kept so that the reply only has to fill the gap."""
    return {**_answer(state, "clarification", question),
            "next_plan": plan.model_copy(update={"clarification_question": question}).model_dump()}


def resolve_context(state: AgentState, runtime: Context) -> dict:
    ctx = runtime.context
    snapshot_id = ctx.repo.current_snapshot_id()
    ctx.emit("context.resolved", "context",
             payload={"snapshot_id": str(snapshot_id) if snapshot_id else None,
                      "has_previous_question": bool(state.get("previous_plan"))})
    update = {"snapshot_id": snapshot_id}
    return update if snapshot_id else update | _answer(state, "insufficient_data", NO_DATA)


def make_plan(state: AgentState, runtime: Context) -> dict:
    ctx, notes, source = runtime.context, [], "model"
    if state["direct"]:
        plan, source = state["plan"], "request"
    else:
        try:
            plan = ctx.llm.generate("plan", system=prompts.PLANNER, schema=Plan,
                                    prompt=prompts.planner_prompt(state["question"], state["previous_plan"]))
        except LLMError as e:
            if not (plan := example_plan(state["question"])):
                return _answer(state, "error", NOT_UNDERSTOOD if e.reason == "invalid_output" else OFFLINE)
            source = "example"
            notes.append("The AI service did not answer, so this example question was calculated without it.")
    ctx.emit("plan.created", "plan",
             payload={"source": source,
                      **plan.model_dump(exclude={"clarification_question"})})
    return {"plan": plan, "notes": notes}


def check_scope(state: AgentState, runtime: Context) -> dict:
    plan = state["plan"]
    if plan.intent == "unsupported":
        return _answer(state, "unsupported", UNSUPPORTED)
    if not MIN_YEAR <= plan.year <= MAX_YEAR:
        return _ask(state, plan, f"Please give a year between {MIN_YEAR} and {MAX_YEAR}.")
    if not 1 <= plan.start_month <= plan.end_month <= 12:
        return _ask(state, plan, "Please give a period of whole months within one calendar year.")
    if not 1 <= plan.threshold_miles <= MAX_THRESHOLD:
        return _ask(state, plan, f"Please give a distance between 1 and {MAX_THRESHOLD:,} miles.")

    if plan.intent == "rank" and plan.investment and (problem := plan.investment.problem()):
        # The wrong value is not kept, so the next answer starts from the defaults.
        return _ask(state, plan.model_copy(update={"investment": None}), problem)

    known, codes = runtime.context.repo.list_airports() if plan.airports else [], []
    for name in plan.airports:
        found = resolve_airport(name, known)
        if not found:
            # Kept like the other gaps, so "I meant SNA" keeps this question's intent and period.
            return _ask(state, plan, f"No airport matching '{name}' is in the loaded data. "
                                     "Please check the name or use its three-letter code.")
        if len(found) > 1:
            listed = "; ".join(f"{a.code} ({a.name}, {a.state})" for a in found[:5])
            return _ask(state, plan, f"'{name}' matches more than one airport: {listed}. "
                                     "Which one do you mean?")
        if found[0].code not in codes:
            codes.append(found[0].code)
    plan = plan.model_copy(update={"airports": codes})

    if plan.intent == "clarification":
        return _ask(state, plan, _model_question(plan))
    if plan.intent == "compare" and len(codes) < 2:
        return _ask(state, plan, f"Which airport should {codes[0]} be compared with?" if codes
                    else "Which airports should be compared?")
    if plan.intent in ("long_haul", "demand", "forecast") and len(codes) != 1:
        return _ask(state, plan, "This analysis covers one airport at a time. Which one do you mean?" if codes
                    else "Which airport do you mean?")
    if plan.intent == "query":
        if plan.query is None:
            return _ask(state, plan, "What should the table show: passengers, seats, departures, delays or "
                                     "cancellations, and by airport, state, month or destination?")
        if codes and plan.region:
            return _ask(state, plan, "Should the table cover the named airports or the whole region?")
    notes = [*state["notes"], *assumed_aliases(state["question"], codes)]
    if plan.region and plan.intent not in ("rank", "query"):
        notes.append(f"This analysis covers the named airports only; the region '{plan.region}' was not used.")
        plan = plan.model_copy(update={"region": None})
    if plan.investment and plan.intent != "rank":
        notes.append("The fee and interest assumptions apply only to rankings, so they were not used.")
        plan = plan.model_copy(update={"investment": None})
    if plan.intent == "rank":
        plan = plan.model_copy(update={"region": plan.region or DEFAULT_REGION, "airports": []})
        if codes:
            notes.append(f"The ranking covers every qualifying airport of {plan.region}; it was not limited to "
                         f"{', '.join(codes)}.")
        if (plan.start_month, plan.end_month) != (1, 12):
            notes.append(f"The ranking always covers a full year, here {plan.year}.")
            plan = plan.model_copy(update={"start_month": 1, "end_month": 12})
    plan = plan.model_copy(update={"clarification_question": None})
    return {"plan": plan, "next_plan": plan.model_dump(), "notes": notes}


def _model_question(plan: Plan) -> str:
    """The model's question is shown only if it is one plain question without figures of its own."""
    q = (plan.clarification_question or "").strip()
    ok = q.endswith("?") and not re.search(r"\d|://|www\.", q)
    return q if ok else "Please name the airport or airports and one period within a calendar year."


def calculate(state: AgentState, runtime: Context) -> dict:
    ctx, plan = runtime.context, state["plan"]
    start, end = plan.period()
    ctx.emit("tool.started", plan.intent, "started",
             payload={"airports": plan.airports, "region": plan.region, "start": str(start),
                      "end_exclusive": str(end)}
             | ({"threshold_miles": plan.threshold_miles} if plan.intent == "long_haul" else {}))
    began = time.monotonic()

    def done(event: str, status: str, **payload) -> None:
        ctx.emit(event, plan.intent, status, duration_ms=round((time.monotonic() - began) * 1000),
                 payload=payload)

    try:
        result = run_tool(ctx.repo, state["snapshot_id"], plan)
    except AnalysisError as e:
        done("tool.failed", "failed", reason=type(e).__name__)
        status = "clarification" if isinstance(e, UnknownAirport | InvalidQuery) else "insufficient_data"
        # A later "and in 2025?" still works after a period without data, but not after an unknown airport.
        keep = {} if isinstance(e, PeriodNotCovered | InvalidQuery) else {"forget_plan": True}
        return _answer(state, status, str(e), notes=state["notes"]) | keep
    except Exception:
        done("tool.failed", "failed", reason="internal")
        raise
    done("tool.completed", "ok", result_status=result.status, rows=len(result.table.rows),
         metrics=len(result.metrics))
    return {"result": result}


def compose(state: AgentState, runtime: Context) -> dict:
    result = state["result"]
    if state["direct"] or result.status == "insufficient_data":
        return {"draft": None}
    try:
        draft = runtime.context.llm.generate(
            "compose", system=prompts.COMPOSER, schema=Draft,
            prompt=prompts.composer_prompt(result, state.get("rejected")))
    except LLMError as e:
        log.info("compose failed: %s", e.reason)
        return {"draft": None, "notes": [*state["notes"], "The AI explanation was unavailable; the "
                                                          "figures are unaffected."]}
    return {"draft": draft.text.strip()}


def check_answer(state: AgentState, runtime: Context) -> dict:
    emit, result, draft, notes = runtime.context.emit, state["result"], state["draft"], state["notes"]
    if draft is not None:
        bad = unsupported_claims(draft, result)
        if not bad:
            emit("answer.validated", "check", payload={"text_source": "model"})
            return _answer(state, result.status, f"{result.summary}\n\n{draft}", source="model",
                           result=result, notes=notes)
        first = "rejected" not in state
        emit("answer.validated", "check", "failed",
             payload={"text_source": "model", "unsupported": len(bad), "will_retry": first})
        if first:
            return {"rejected": bad[:10]}
        notes = [*notes, "The AI explanation stated things the calculation does not support, so it was "
                         "left out."]
    emit("answer.validated", "check", payload={"text_source": "deterministic"})
    return _answer(state, result.status, result.summary, result=result, notes=notes)


def _unless_answered(next_node: str):
    return lambda state: END if state.get("answer") else next_node


def build_graph():
    g = StateGraph(AgentState, context_schema=RunContext)
    steps = [("resolve_context", resolve_context), ("make_plan", make_plan), ("check_scope", check_scope),
             ("calculate", calculate), ("compose", compose)]
    for name, node in [*steps, ("check_answer", check_answer)]:
        g.add_node(name, node)
    g.add_edge(START, "resolve_context")
    for (name, _), (following, _) in zip(steps, steps[1:], strict=False):
        g.add_conditional_edges(name, _unless_answered(following), [following, END])
    g.add_edge("compose", "check_answer")
    g.add_conditional_edges("check_answer", _unless_answered("compose"), ["compose", END])
    return g.compile()
