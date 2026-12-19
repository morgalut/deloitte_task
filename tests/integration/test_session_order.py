"""Run admission, context commits and deferred result recovery on PostgreSQL; no model or snapshot needed."""
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from airport_intel.config import Settings
from airport_intel.domain.answer import Answer
from airport_intel.infrastructure.events.run_store import RunStore

pytestmark = pytest.mark.db


@pytest.fixture
def stores():
    engine = create_engine(Settings().database_url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT request_order FROM agent.run LIMIT 0"))
    except Exception as error:
        engine.dispose()
        pytest.skip(f"database at migration 0006 unavailable: {type(error).__name__}")
    first, second = RunStore(engine), RunStore(engine)
    session_ids = []
    try:
        first.start_heartbeat()
        second.start_heartbeat()
        for _ in range(2):
            session_ids.append(first.create_session())
        yield first, second, session_ids
    finally:
        first.stop_heartbeat()
        second.stop_heartbeat()
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM agent.run WHERE session_id = ANY(:ids)"), {"ids": session_ids})
            connection.execute(text("DELETE FROM agent.conversation WHERE session_id = ANY(:ids)"),
                               {"ids": session_ids})
        engine.dispose()


def result(run_id, session_id):
    return Answer(run_id=str(run_id), session_id=str(session_id), snapshot_id=None, status="ok",
                  text="Calculated answer", text_source="deterministic")


def test_second_server_cannot_start_followup_before_prior_context_commits(stores):
    first, second, (session_id, other_session) = stores
    older, _, _ = first.create_run(session_id, "first", None, "first", {})
    newer, _, _ = second.create_run(session_id, "follow-up", None, "second", {})
    independent, _, _ = second.create_run(other_session, "other", None, "other", {})
    assert second.claim_run(newer, session_id) == "waiting"
    assert first.claim_run(older, session_id) == "ready"
    assert second.claim_run(independent, other_session) == "ready"
    assert second.claim_run(newer, session_id) == "waiting"
    plan = {"intent": "long_haul", "airports": ["ANC"], "year": 2024}
    first.finish(older, "COMPLETED", result(older, session_id), duration_ms=10, next_plan=plan)
    assert second.claim_run(newer, session_id) == "ready"
    assert second.last_plan(session_id) == plan
    assert first.claim_run(older, session_id) == "finished"
    assert second.finish(newer, "COMPLETED", result(newer, session_id), duration_ms=10)
    second.finish(independent, "COMPLETED", result(independent, other_session), duration_ms=10)


def test_deferred_save_reconciles_a_live_owners_run_and_preserves_context(stores):
    first, second, (session_id, _) = stores
    run_id, _, _ = first.create_run(session_id, "first", None, "fingerprint", {})
    assert first.claim_run(run_id, session_id) == "ready"
    first.defer_finish(run_id, "COMPLETED", result(run_id, session_id), duration_ms=10,
                       next_plan={"airports": ["BOS"]})
    first.retry_pending_finishes()
    first.retry_pending_finishes()
    assert second.get_run(run_id)["state"] == "COMPLETED"
    assert second.last_plan(session_id) == {"airports": ["BOS"]}
    terminal = [event for event in second.events_after(run_id, 0)
                if event["event_type"] == "request.completed"]
    assert len(terminal) == 1


def test_duplicate_request_keeps_its_place_in_the_session(stores):
    first, second, (session_id, _) = stores
    key = str(uuid4())
    run_id, _, _ = first.create_run(session_id, "same question", key, "fingerprint", {})
    assert second.create_run(session_id, "same question", key, "fingerprint", {}) == (run_id, "STARTED", False)
    assert first.claim_run(run_id, session_id) == "ready"
    first.finish(run_id, "COMPLETED", result(run_id, session_id), duration_ms=10)
