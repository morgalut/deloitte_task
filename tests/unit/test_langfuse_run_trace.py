"""One Langfuse trace per run, with the model generations and the tool span as its children.

A fake client stands in for Langfuse. Like the real SDK it keeps the current span in a context variable,
so a generation started in the model-call thread only finds its parent if the context is carried there.
"""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from decimal import Decimal
from itertools import count
from unittest.mock import create_autospec
from uuid import uuid4

import pytest

from airport_intel.agent import graph
from airport_intel.agent.plan import Plan
from airport_intel.application.ports import LLMReply
from airport_intel.bootstrap import Services
from airport_intel.domain.airport import Airport
from airport_intel.domain.answer import ResultMetric, ScopeView, Table, ToolResult
from airport_intel.infrastructure.events.run_store import RunStore
from airport_intel.infrastructure.llm.traced import TracedProvider
from airport_intel.infrastructure.observability import langfuse_run

_current = ContextVar("fake_current_span", default=None)
_ids = count(1)


class FakeObservation:
    def __init__(self, parent, **start):
        self.start, self.parent, self.fields, self.ended = start, parent, {}, False
        self.id = f"obs-{next(_ids)}"
        self.trace_id = parent.trace_id if parent else f"trace-{next(_ids)}"

    def update(self, **fields):
        metadata = fields.pop("metadata", None)
        if metadata is not None:
            self.fields.setdefault("metadata", {}).update(metadata)
        self.fields.update(fields)
        return self

    def end(self):
        self.ended = True
        return self


class FakeLangfuse:
    def __init__(self, broken=False):
        self.observations, self.broken, self.flushed = [], broken, False

    @contextmanager
    def start_as_current_observation(self, **kwargs):
        if self.broken:
            raise RuntimeError("langfuse down")
        root = FakeObservation(_current.get(), **kwargs)
        self.observations.append(root)
        token = _current.set(root)
        try:
            yield root
        finally:
            _current.reset(token)
            root.end()

    def start_observation(self, **kwargs):
        if self.broken:
            raise RuntimeError("langfuse down")
        self.observations.append(FakeObservation(_current.get(), **kwargs))
        return self.observations[-1]

    def flush(self):
        self.flushed = True

    def named(self, name):
        return [o for o in self.observations if o.start["name"] == name]


class FakeRepo:
    def current_snapshot_id(self):
        return uuid4()

    def list_airports(self, search=None, region=None):
        return [Airport(1, "ANC", "Ted Stevens Anchorage International", "Anchorage", "AK")]


class FakeModel:
    def __init__(self, *replies, model="m-main"):
        self.model, self.replies = model, list(replies)

    def generate(self, *, system, prompt, schema, max_output_tokens, timeout_s):
        return LLMReply(schema.model_validate(self.replies.pop(0)), input_tokens=100, output_tokens=None)


def tool_result(plan: Plan) -> ToolResult:
    start, end = plan.period()
    return ToolResult(
        tool=plan.intent, status="ok", title="Long-haul share", summary="In 2025, 2.8% were long-haul.",
        scope=ScopeView(airports=plan.airports, start=start, end_exclusive=end, direction="outbound",
                        service="all", parameters={"threshold_miles": plan.threshold_miles}),
        metrics=[ResultMetric(metric_id="share", label="Share", value=Decimal("0.028"), unit="fraction",
                              state="observed")],
        table=Table(columns=[], rows=[]), assumptions=[], limitations=[], evidence=[])


@pytest.fixture
def propagated(monkeypatch):
    seen = []
    monkeypatch.setattr(graph, "run_tool", lambda repo, snapshot_id, plan: tool_result(plan))
    monkeypatch.setattr(langfuse_run, "_propagate_attributes", lambda **kw: seen.append(kw) or nullcontext())
    return seen


def run(langfuse, models, plan=None, message="Share of long-haul flights out of Anchorage in 2025?"):
    store = create_autospec(RunStore, instance=True)
    store.create_run.side_effect = lambda *args: (uuid4(), "STARTED", True)
    store.claim_run.return_value = "ready"
    store.last_plan.return_value = None
    llms = [TracedProvider(m, langfuse) for m in models] if langfuse else models
    service = Services(store, FakeRepo(), llms, langfuse=langfuse)
    session_id = uuid4()
    run_id, _ = service.start_run(session_id, message, None, plan)
    service.close()
    return store, run_id, session_id


def test_one_run_is_one_trace_with_nested_generations_and_tool_span(propagated):
    langfuse = FakeLangfuse()
    model = FakeModel({"intent": "long_haul", "airports": ["Anchorage"], "year": 2025},
                      {"text": "The share counts departures by the length of each nonstop leg."})
    store, run_id, session_id = run(langfuse, [model])

    [root] = langfuse.named("question")
    assert root.parent is None and root.ended and root.start["input"].startswith("Share of long-haul")
    assert root.fields["metadata"]["run_id"] == str(run_id) and root.fields["metadata"]["intent"] == "long_haul"
    assert root.fields["metadata"]["direct"] is False and root.fields["metadata"]["models"] == ["m-main"]
    assert root.fields["metadata"]["snapshot_id"]
    assert root.fields["output"]["status"] == "ok" and root.fields["output"]["text_source"] == "model"
    assert "table" not in root.fields["output"]
    [attrs] = propagated
    assert attrs["session_id"] == str(session_id) and attrs["metadata"]["run_id"] == str(run_id)

    others = [o for o in langfuse.observations if o is not root]
    assert {o.start["name"] for o in others} == {"Plan", "Draft", "plan", "long_haul", "check"}
    assert all(o.parent is root and o.trace_id == root.trace_id and o.ended for o in others)
    plan_gen, draft_gen = langfuse.named("Plan")[0], langfuse.named("Draft")[0]
    assert plan_gen.start["metadata"] == {"stage": "plan", "attempt": 1, "retry": False, "fallback": False,
                                          "run_id": str(run_id)}
    assert draft_gen.start["metadata"]["stage"] == "compose"
    assert plan_gen.fields["usage_details"] == {"input": 100}  # the unknown output count is not sent as 0

    [tool] = langfuse.named("long_haul")
    assert tool.start["as_type"] == "tool" and tool.start["input"]["airports"] == ["ANC"]
    assert tool.fields["metadata"]["result_status"] == "ok" and tool.fields["output"]["rows"] == 0
    assert tool.fields["metadata"]["duration_ms"] is not None
    assert langfuse.named("check")[0].fields["output"] == {"accepted": True, "text_source": "model",
                                                           "rejected_claims": 0}
    store.set_trace_id.assert_called_once_with(run_id, root.trace_id)
    assert langfuse.flushed


def test_tool_request_trace_is_marked_direct(propagated):
    langfuse = FakeLangfuse()
    run(langfuse, [], plan=Plan(intent="long_haul", airports=["ANC"], year=2025))
    [root] = langfuse.named("question")
    assert root.fields["metadata"]["direct"] is True and root.fields["output"]["text_source"] == "deterministic"
    assert not langfuse.named("Plan") and langfuse.named("long_haul")[0].parent is root


def test_broken_langfuse_does_not_fail_the_run(propagated):
    store, run_id, _ = run(FakeLangfuse(broken=True), [], plan=Plan(intent="long_haul", airports=["ANC"]))
    state, answer = store.finish.call_args.args[1:3]
    assert state == "COMPLETED" and answer.status == "ok"
    store.set_trace_id.assert_not_called()


def test_langfuse_failing_mid_run_does_not_fail_the_run(propagated):
    langfuse = FakeLangfuse()
    langfuse.start_observation = lambda **kw: (_ for _ in ()).throw(RuntimeError("langfuse down"))
    store, _, _ = run(langfuse, [], plan=Plan(intent="long_haul", airports=["ANC"]))
    assert store.finish.call_args.args[1] == "COMPLETED"
    assert langfuse.named("question")[0].ended


def test_no_keys_means_no_client_and_no_trace(monkeypatch, propagated):
    import langfuse as sdk

    monkeypatch.setattr(sdk, "Langfuse", lambda **kw: pytest.fail("no client without keys"))
    from airport_intel.infrastructure.llm.traced import langfuse_client
    assert langfuse_client(None, None, "http://x") is None
    store, _, _ = run(None, [], plan=Plan(intent="long_haul", airports=["ANC"]))
    assert store.finish.call_args.args[1] == "COMPLETED"
    store.set_trace_id.assert_not_called()
    assert not propagated
