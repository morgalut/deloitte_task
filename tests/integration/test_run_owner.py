"""Startup cleanup fails only runs whose owning server is gone. Every row made here is deleted."""
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text

from airport_intel.config import Settings
from airport_intel.infrastructure.events.run_store import RunStore

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def engine(dsn):
    engine = create_engine(Settings().database_url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1 FROM agent.worker LIMIT 1"))
    except Exception as e:
        pytest.skip(f"no database at revision 0003: {type(e).__name__}")
    yield engine
    engine.dispose()


@pytest.fixture
def stores(engine):
    made: list[RunStore] = []
    sessions: list[UUID] = []

    def make() -> tuple[RunStore, UUID]:
        store = RunStore(engine)
        made.append(store)
        sessions.append(store.create_session())
        return store, sessions[-1]

    yield make
    for store in made:
        store.stop_heartbeat()
    with engine.begin() as c:
        c.execute(text("DELETE FROM agent.run WHERE session_id = ANY(:s)"), {"s": sessions})
        c.execute(text("DELETE FROM agent.conversation WHERE session_id = ANY(:s)"), {"s": sessions})
        c.execute(text("DELETE FROM agent.worker WHERE owner_id = ANY(:o)"), {"o": [s.owner_id for s in made]})


def state(engine, run_id: UUID) -> tuple[str, str]:
    with engine.connect() as c:
        return c.execute(text("""
            SELECT r.state, (SELECT event_type FROM observability.run_event e WHERE e.run_id = r.run_id
                             ORDER BY sequence DESC LIMIT 1)
            FROM agent.run r WHERE r.run_id = :r"""), {"r": run_id}).one()


def test_run_of_a_live_owner_survives_another_servers_startup(engine, stores):
    live, session = stores()
    live.start_heartbeat(interval_s=3600)
    run_id, _, _ = live.create_run(session, "q", None, "f", {})
    live.mark_running(run_id)
    queued, _, _ = live.create_run(session, "q2", None, "f2", {})

    other, _ = stores()
    other.start_heartbeat(interval_s=3600)
    other.fail_interrupted()

    assert state(engine, run_id) == ("RUNNING", "request.started")
    assert state(engine, queued) == ("STARTED", "request.started")
    with engine.connect() as c:
        owner = c.execute(text("SELECT owner_id FROM agent.run WHERE run_id = :r"), {"r": run_id}).scalar()
    assert owner == live.owner_id


def test_stale_run_of_a_dead_owner_is_failed(engine, stores):
    dead, session = stores()
    dead.start_heartbeat(interval_s=3600)
    run_id, _, _ = dead.create_run(session, "q", None, "f", {})
    with engine.begin() as c:  # the owner stopped beating three minutes ago
        c.execute(text("UPDATE agent.worker SET heartbeat_at = now() - interval '3 minutes' WHERE owner_id = :o"),
                  {"o": dead.owner_id})

    other, _ = stores()
    other.start_heartbeat(interval_s=3600)
    assert other.fail_interrupted() >= 1
    assert state(engine, run_id) == ("FAILED", "request.failed")
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM agent.worker WHERE owner_id = :o"),
                         {"o": dead.owner_id}).scalar() == 0
    with engine.connect() as c:
        payload = c.execute(text("""SELECT payload FROM observability.run_event WHERE run_id = :r
                                    ORDER BY sequence DESC LIMIT 1"""), {"r": run_id}).scalar()
    assert payload == {"state": "FAILED", "reason": "interrupted"}


def test_run_of_an_owner_that_never_beat_is_failed(engine, stores):
    """A process that crashed before its first beat, or a store used without a server, owns nothing live."""
    silent, session = stores()
    run_id, _, _ = silent.create_run(session, "q", None, "f", {})
    other, _ = stores()
    other.start_heartbeat(interval_s=3600)
    other.fail_interrupted()
    assert state(engine, run_id) == ("FAILED", "request.failed")


def test_legacy_rows_without_an_owner_are_failed_once_old(engine, stores):
    store, session = stores()
    old, recent = uuid4(), uuid4()
    with engine.begin() as c:
        for run_id, age in ((old, "10 minutes"), (recent, "5 seconds")):
            c.execute(text("""INSERT INTO agent.run (run_id, session_id, question, state, started_at)
                              VALUES (:r, :s, 'q', 'RUNNING', now() - CAST(:age AS interval))"""),
                      {"r": run_id, "s": session, "age": age})
    store.start_heartbeat(interval_s=3600)
    store.fail_interrupted()
    assert state(engine, old) == ("FAILED", "request.failed")
    assert state(engine, recent) == ("RUNNING", None)


def test_heartbeat_thread_keeps_the_owner_fresh_and_sweeps(engine, stores):
    dead, session = stores()
    run_id, _, _ = dead.create_run(session, "q", None, "f", {})
    live, _ = stores()
    live.start_heartbeat(interval_s=0.05)
    with engine.connect() as c:
        first = c.execute(text("SELECT heartbeat_at FROM agent.worker WHERE owner_id = :o"),
                          {"o": live.owner_id}).scalar()
    for _ in range(100):
        if state(engine, run_id)[0] == "FAILED":
            break
        live._stop.wait(0.05)
    assert state(engine, run_id) == ("FAILED", "request.failed")
    with engine.connect() as c:
        later = c.execute(text("SELECT heartbeat_at FROM agent.worker WHERE owner_id = :o"),
                          {"o": live.owner_id}).scalar()
    assert later > first
    live.stop_heartbeat()
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM agent.worker WHERE owner_id = :o"),
                         {"o": live.owner_id}).scalar() == 0
