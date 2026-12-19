"""Regression checks for request identity, follow-up ordering and answer repair; no external services."""
from datetime import date
from threading import Event
from unittest.mock import Mock, create_autospec
from uuid import uuid4

import pytest

from airport_intel.agent import graph, tools
from airport_intel.agent.grounding import unsupported_claims
from airport_intel.agent.plan import Plan
from airport_intel.agent.state import RunContext
from airport_intel.bootstrap import Busy, Services
from airport_intel.domain.airport import Airport
from airport_intel.domain.answer import Answer, ScopeView, Table, ToolResult
from airport_intel.domain.errors import AnalysisError
from airport_intel.infrastructure.events.run_store import RunStore


def answer(state):
    return Answer(run_id=state["run_id"], session_id=state["session_id"], snapshot_id=None,
                  status="ok", text="Calculated result.", text_source="deterministic")


@pytest.fixture
def services():
    store = create_autospec(RunStore, instance=True)
    store.create_run.side_effect = lambda *args: (uuid4(), "STARTED", True)
    store.last_plan.return_value = None
    store.claim_run.return_value = "ready"
    service = Services(store, Mock(), [])
    service._graph = Mock()
    service._graph.invoke.side_effect = lambda state, **kw: {"answer": answer(state)}
    try:
        yield service, store
    finally:
        service.close()


def test_request_fingerprint_includes_message_and_tool_arguments(services):
    service, store = services
    session = uuid4()
    plan = Plan(intent="long_haul", airports=["ANC"])
    service.start_run(session, "Analyze flights", "a", plan)
    service.start_run(session, "Analyze flights", "b", Plan.model_validate(plan.model_dump()))
    service.start_run(session, "Analyze flights", "c", plan.model_copy(update={"threshold_miles": 3500}))
    service.start_run(session, "Different question", "d", plan)
    service.start_run(session, "Analyze flights", "e", None)
    fingerprints = [call.args[3] for call in store.create_run.call_args_list]
    assert fingerprints[0] == fingerprints[1]
    assert len(set(fingerprints)) == 4
    assert all(isinstance(value, str) and len(value) == 64 for value in fingerprints)
    assert store.create_run.call_args_list[0].args[4] == {"source": "tool_request"}


def test_duplicate_request_does_not_schedule_another_worker(services):
    service, store = services
    run_id = uuid4()
    store.create_run.side_effect = [(run_id, "STARTED", True), (run_id, "STARTED", False)]
    session = uuid4()
    service.start_run(session, "Question", "same-key", None)
    service.start_run(session, "Question", "same-key", None)
    service.close()
    assert service._graph.invoke.call_count == 1


def test_forget_plan_is_forwarded_to_storage(services):
    service, store = services
    service._graph.invoke.side_effect = lambda state, **kw: {
        "answer": answer(state), "next_plan": {"intent": "demand"}, "forget_plan": True,
    }
    service.start_run(uuid4(), "Question", None, None)
    service.close()
    assert store.finish.call_args.kwargs["forget_plan"] is True


def test_followups_wait_for_committed_context_without_blocking_other_sessions(services):
    service, store = services
    first_started, release_first, other_finished = Event(), Event(), Event()
    plans, observed = {}, []
    session, other_session = uuid4(), uuid4()
    store.last_plan.side_effect = lambda sid: plans.get(str(sid))

    def finish(run_id, run_state, result, **kwargs):
        plans[result.session_id] = kwargs.get("next_plan")
        return True

    store.finish.side_effect = finish

    def invoke(state, **kwargs):
        question = state["question"]
        observed.append((question, state["previous_plan"]))
        if question == "first":
            first_started.set()
            if not release_first.wait(5):
                raise RuntimeError("test did not release first run")
        if question == "other":
            other_finished.set()
        return {"answer": answer(state), "next_plan": {"question": question}}

    service._graph.invoke.side_effect = invoke
    try:
        service.start_run(session, "first", None, None)
        assert first_started.wait(5)
        service.start_run(session, "follow-up", None, None)
        service.start_run(other_session, "other", None, None)
        assert other_finished.wait(5)
        assert "follow-up" not in [question for question, _ in observed]
    finally:
        release_first.set()
    service.close()
    assert ("follow-up", {"question": "first"}) in observed
    assert plans[str(session)] == {"question": "follow-up"}


def test_closed_service_rejects_new_runs_before_creating_them(services):
    service, store = services
    service.close()
    with pytest.raises(Busy):
        service.start_run(uuid4(), "Question", None, None)
    store.create_run.assert_not_called()


@pytest.fixture
def result():
    return ToolResult(tool="long_haul", status="ok", title="Long-haul share",
                      summary="The calculated share is 20%.",
                      scope=ScopeView(airports=["ANC"], start=date(2025, 1, 1),
                                      end_exclusive=date(2026, 1, 1), direction="outbound", service="all"),
                      metrics=[], table=Table(columns=[], rows=[]), assumptions=[], limitations=[], evidence=[])


def test_graph_repairs_once_then_uses_deterministic_summary(monkeypatch, result):
    repo, llm, emit = Mock(), Mock(), Mock()
    repo.current_snapshot_id.return_value = uuid4()
    repo.list_airports.return_value = [Airport(1, "ANC", "Anchorage", "Anchorage", "AK")]
    llm.generate.side_effect = [
        Plan(intent="long_haul", airports=["ANC"]),
        graph.Draft(text="The calculated share is 99% of flights."),
        graph.Draft(text="The calculated share is 99% of flights."),
    ]
    monkeypatch.setattr(graph, "run_tool", lambda *args: result)
    final = graph.build_graph().invoke(
        {"run_id": str(uuid4()), "session_id": str(uuid4()), "question": "Analyze Anchorage",
         "direct": False, "previous_plan": None, "notes": []},
        context=RunContext(repo, llm, emit))
    assert llm.generate.call_count == 3
    assert final["rejected"]
    assert final["next_plan"]["airports"] == ["ANC"]
    assert final["answer"].text_source == "deterministic"
    assert final["answer"].text == result.summary


def test_source_causal_wording_does_not_allow_unrelated_model_causes(result):
    result.limitations = ["Because route coverage is incomplete, this result has limitations."]
    assert unsupported_claims("Flights were cancelled because the runway was damaged.", result)
    assert unsupported_claims("The share was 99%.", result)
    assert not unsupported_claims("The result describes reported departures within the selected scope.", result)


@pytest.mark.parametrize("plan", [Plan(intent="unsupported"), Plan(intent="long_haul"),
                                 Plan(intent="demand", airports=["ANC", "BOS"]),
                                 Plan(intent="compare", airports=["ANC"])])
def test_dispatch_rejects_unchecked_plans(plan):
    with pytest.raises(AnalysisError):
        tools.run_tool(Mock(), uuid4(), plan)


@pytest.mark.parametrize("module,expected", [
    ("airport_intel.application.demand_analysis", AnalysisError),
    ("airport_intel.application.internal_helper", ModuleNotFoundError),
    ("external_dependency", ModuleNotFoundError),
])
def test_only_missing_optional_tool_is_reported_as_unavailable(monkeypatch, module, expected):
    def missing(*args):
        raise ModuleNotFoundError(name=module)

    monkeypatch.setitem(tools.TOOLS, "demand", missing)
    with pytest.raises(expected):
        tools.run_tool(Mock(), uuid4(), Plan(intent="demand", airports=["ANC"]))
