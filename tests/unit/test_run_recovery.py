"""Saving and ordering regressions without network, paid models or a database."""
from threading import Event, Lock
from unittest.mock import Mock, create_autospec
from uuid import uuid4

from airport_intel import bootstrap
from airport_intel.bootstrap import Services
from airport_intel.domain.answer import Answer
from airport_intel.infrastructure.events.run_store import RunStore


def answer(run_id=None, session_id=None, text="Calculated answer"):
    return Answer(run_id=str(run_id or uuid4()), session_id=str(session_id or uuid4()), snapshot_id=None,
                  status="ok", text=text, text_source="deterministic")


def test_pending_result_survives_database_errors_then_saves_once():
    store = RunStore(Mock())
    result = answer()
    run_id = uuid4()
    store.finish = Mock(side_effect=[RuntimeError("database down"), True])
    store.defer_finish(run_id, "COMPLETED", result, duration_ms=12,
                       next_plan={"airports": ["ANC"]}, forget_plan=False)
    store.retry_pending_finishes()
    store.retry_pending_finishes()
    store.retry_pending_finishes()
    assert store.finish.call_count == 2
    assert store.finish.call_args.args == (run_id, "COMPLETED", result)
    assert store.finish.call_args.kwargs["next_plan"] == {"airports": ["ANC"]}


def test_permanently_invalid_result_is_replaced_by_a_terminal_failure():
    store = RunStore(Mock())
    original = answer()

    def finish(run_id, state, result, **kwargs):
        if state != "FAILED":
            raise ValueError("invalid result")
        assert result.snapshot_id is None and result.status == "error"
        assert result.session_id == original.session_id
        return True

    store.finish = Mock(side_effect=finish)
    store.defer_finish(uuid4(), "COMPLETED", original, duration_ms=12)
    for _ in range(8):
        store.retry_pending_finishes()
    assert store.finish.call_count == 6
    assert store.finish.call_args.args[1] == "FAILED"


def test_worker_retries_saves_then_defers_for_heartbeat(monkeypatch):
    monkeypatch.setattr(bootstrap, "FINISH_RETRY_DELAYS", (0, 0))
    store = create_autospec(RunStore, instance=True)
    store.claim_run.return_value = "ready"
    store.last_plan.return_value = None
    store.finish.side_effect = RuntimeError("database unavailable")
    service = Services(store, Mock(), [])
    service._graph = Mock()
    service._graph.invoke.side_effect = lambda state, **kw: {
        "answer": answer(state["run_id"], state["session_id"]),
        "next_plan": {"intent": "long_haul", "airports": ["ANC"]},
    }
    try:
        assert service._work(uuid4(), uuid4(), "Question", None) is True
        assert store.finish.call_count == 3
        store.defer_finish.assert_called_once()
        assert store.defer_finish.call_args.kwargs["next_plan"]["airports"] == ["ANC"]
    finally:
        service.close()


def test_cross_server_followup_waits_for_the_predecessors_saved_plan():
    """Both Services instances must honor the store's turn result before reading conversation context."""
    lock = Lock()
    rows, plans, observed = {}, {}, []
    first_running, release_first, second_waiting = Event(), Event(), Event()
    store = create_autospec(RunStore, instance=True)

    def create(session_id, message, *args):
        with lock:
            run_id = uuid4()
            rows[run_id] = {"session_id": session_id, "state": "STARTED", "question": message}
            return run_id, "STARTED", True

    def claim(run_id, session_id):
        with lock:
            head = next(r for r, row in rows.items()
                        if row["session_id"] == session_id and row["state"] in ("STARTED", "RUNNING"))
            if head != run_id:
                second_waiting.set()
                return "waiting"
            rows[run_id]["state"] = "RUNNING"
            return "ready"

    def finish(run_id, state, result, **kw):
        with lock:
            plans[result.session_id] = kw.get("next_plan")
            rows[run_id]["state"] = state
            return True

    def invoke(state, **kw):
        observed.append((state["question"], state["previous_plan"]))
        if state["question"] == "first":
            first_running.set()
            if not release_first.wait(5):
                raise RuntimeError("test did not release first request")
        return {"answer": answer(state["run_id"], state["session_id"]),
                "next_plan": {"question": state["question"]}}

    store.create_run.side_effect = create
    store.claim_run.side_effect = claim
    store.finish.side_effect = finish
    store.last_plan.side_effect = lambda sid: plans.get(str(sid))
    services = [Services(store, Mock(), []) for _ in range(2)]
    for service in services:
        service._graph = Mock(invoke=invoke)
    session = uuid4()
    try:
        services[0].start_run(session, "first", None, None)
        assert first_running.wait(5)
        services[1].start_run(session, "follow-up", None, None)
        assert second_waiting.wait(5)
        assert observed == [("first", None)]
    finally:
        release_first.set()
        for service in services:
            service.close()
    assert observed == [("first", None), ("follow-up", {"question": "first"})]
    assert plans[str(session)] == {"question": "follow-up"}


def test_waiting_turns_do_not_starve_other_sessions(monkeypatch):
    monkeypatch.setattr(bootstrap, "WORKERS", 1)
    store = create_autospec(RunStore, instance=True)
    store.create_run.side_effect = lambda *args: (uuid4(), "STARTED", True)
    store.last_plan.return_value = None
    waiting, progress = Event(), Event()
    held_session = uuid4()

    def claim(run_id, session_id):
        if session_id == held_session and not progress.is_set():
            waiting.set()
            return "waiting"
        return "ready"

    store.claim_run.side_effect = claim
    service = Services(store, Mock(), [])

    def invoke(state, **kw):
        if state["question"] == "other session":
            progress.set()
        return {"answer": answer(state["run_id"], state["session_id"])}

    service._graph = Mock(invoke=invoke)
    try:
        service.start_run(held_session, "waiting request", None, None)
        assert waiting.wait(5)
        service.start_run(uuid4(), "other session", None, None)
        assert progress.wait(5)
    finally:
        progress.set()
        service.close()
