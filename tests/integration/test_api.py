"""The HTTP API on the real database and snapshot, with a fake model. Every session made here is deleted."""
import json
import time
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from airport_intel.application.ports import LLMError, LLMReply
from airport_intel.bootstrap import Services, build_services
from airport_intel.config import Settings
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository
from airport_intel.infrastructure.events.run_store import RunStore
from airport_intel.main import create_app
from airport_intel.presentation.api import run_events

pytestmark = [pytest.mark.db, pytest.mark.snapshot]
QUESTION = "What is the percentage of long haul flights out of Anchorage airport?"
TOOL = {"tool": "long_haul", "args": {"airport": "ANC", "year": 2025, "threshold_miles": 3000}}


class FakeModel:
    model = "fake-model"

    def __init__(self):
        self.replies, self.delay = [], 0.0

    def generate(self, *, system, prompt, schema, max_output_tokens, timeout_s):
        time.sleep(self.delay)
        reply = self.replies.pop(0) if self.replies else LLMError("connection", retryable=True)
        if isinstance(reply, Exception):
            raise reply
        return LLMReply(schema.model_validate(reply), input_tokens=120, output_tokens=None)


@pytest.fixture(scope="module")
def engine(snapshot):
    return create_engine(Settings().database_url)


@pytest.fixture
def model():
    return FakeModel()


@pytest.fixture
def client(engine, model):
    query = create_engine(Settings().database_query_url)
    services = Services(RunStore(engine), PostgresAnalyticsRepository(engine, query), [model])
    sessions = []
    original = services.store.create_session

    def tracked():
        sessions.append(original())
        return sessions[-1]

    services.store.create_session = tracked
    with TestClient(create_app(services=services)) as c:
        yield c
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM agent.run WHERE session_id = ANY(:s)"), {"s": sessions})
        conn.execute(text("DELETE FROM agent.conversation WHERE session_id = ANY(:s)"), {"s": sessions})


def session(client) -> str:
    response = client.post("/api/sessions")
    assert response.status_code == 201
    return response.json()["session_id"]


def ask(client, sid, message=QUESTION, **body) -> dict:
    response = client.post(f"/api/sessions/{sid}/runs", json={"message": message, **body})
    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{response.json()['run_id']}").json()
        if run["finished_at"]:
            return run
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def events(client, run_id, last=None) -> list[dict]:
    headers = {"Last-Event-ID": str(last)} if last is not None else {}
    with client.stream("GET", f"/api/runs/{run_id}/events", headers=headers) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = r.read().decode()
    frames = [f for f in body.split("\n\n") if f.startswith("id:")]
    parsed = []
    for frame in frames:
        lines = dict(line.split(": ", 1) for line in frame.splitlines())
        assert lines["event"] == "run_event"
        data = json.loads(lines["data"])
        assert int(lines["id"]) == data["sequence"]
        parsed.append(data)
    return parsed


def test_question_answer_and_follow_up(client, model):
    sid = session(client)
    explanation = {"text": "The share counts each nonstop leg by its own distance."}
    model.replies = [{"intent": "long_haul", "airports": ["Anchorage"]}, explanation]
    first = ask(client, sid)
    assert first["state"] == "COMPLETED" and first["answer"]["text_source"] == "model"
    metrics = {m["metric_id"]: m["value"] for m in first["answer"]["result"]["metrics"]}
    assert metrics["long_haul_share_scheduled_pax"].startswith("0.0277")

    model.replies = [{"intent": "long_haul", "airports": ["ANC"], "threshold_miles": 2500}, explanation]
    second = ask(client, sid, "what about 2500 miles?")
    assert second["answer"]["result"]["scope"]["parameters"] == {"threshold_miles": 2500}
    history = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    assert [m["question"] for m in history] == [QUESTION, "what about 2500 miles?"]


def test_event_order_and_unique_sequence(client, model):
    model.replies = [{"intent": "long_haul", "airports": ["ANC"]}, {"text": "Each nonstop leg counts once."}]
    run = ask(client, session(client))
    stream = events(client, run["run_id"])
    assert [e["sequence"] for e in stream] == list(range(1, len(stream) + 1))
    assert len({e["event_id"] for e in stream}) == len(stream)
    assert [e["event_type"] for e in stream] == [
        "request.started", "context.resolved", "llm.started", "llm.completed", "plan.created", "tool.started",
        "tool.completed", "llm.started", "llm.completed", "answer.validated", "request.completed"]
    llm = next(e for e in stream if e["event_type"] == "llm.completed")["payload"]
    assert llm == {"model": "fake-model", "input_tokens": 120, "output_tokens": None}
    assert all("Anchorage" not in json.dumps(e["payload"]) or e["event_type"] == "plan.created" for e in stream)


def test_sse_replays_after_last_event_id(client, model):
    run = ask(client, session(client), "Long-haul at ANC", tool_request=TOOL)
    full = events(client, run["run_id"])
    replay = events(client, run["run_id"], last=3)
    assert replay == full[3:] and replay[-1]["event_type"] == "request.completed"
    assert events(client, run["run_id"], last=full[-1]["sequence"]) == []


def test_sse_follows_a_running_run_with_heartbeats(client, model, monkeypatch):
    monkeypatch.setattr(run_events, "HEARTBEAT_SECONDS", 0.2)
    model.delay = 1.0
    model.replies = [{"intent": "unsupported"}]
    sid = session(client)
    run_id = client.post(f"/api/sessions/{sid}/runs", json={"message": "Write a poem"}).json()["run_id"]
    with client.stream("GET", f"/api/runs/{run_id}/events") as r:
        body = r.read().decode()
    assert ": heartbeat" in body and "request.completed" in body


def test_tool_request_works_without_a_model(client, model):
    run = ask(client, session(client), "Long-haul share at ANC", tool_request=TOOL)
    assert run["answer"]["text_source"] == "deterministic" and run["answer"]["status"] == "ok"
    assert "2.8%" in run["answer"]["text"]
    assert model.replies == []  # not called


def test_query_request_and_question_give_the_same_table(client, model):
    sid = session(client)
    choice = {"subject": "routes", "dimensions": ["destination"], "metrics": ["passengers"], "limit": 5}
    direct = ask(client, sid, "ANC routes", tool_request={"tool": "query", "args": {**choice, "airports": ["anc"]}})
    assert direct["state"] == "COMPLETED" and direct["answer"]["result"]["tool"] == "query"
    table = direct["answer"]["result"]["table"]
    assert len(table["rows"]) == 5 and table["rows"][0]["destination"] == "SEA"
    model.replies = [{"intent": "query", "airports": ["Anchorage"], "query": choice},
                     {"text": "Passengers are counted on each nonstop leg."}]
    asked = ask(client, sid, "Top 5 routes from Anchorage")
    assert asked["answer"]["text_source"] == "model" and asked["answer"]["result"]["table"] == table


def test_query_request_mistakes_are_explained(client):
    args = {"subject": "traffic", "dimensions": ["airport"], "metrics": ["delay_rate"]}
    run = ask(client, session(client), "q", tool_request={"tool": "query", "args": args})
    assert run["answer"]["status"] == "clarification" and "delay_rate is not available" in run["answer"]["text"]


def test_offline_model_gives_the_offline_message(client, model):
    run = ask(client, session(client), "long haul share at Boston")
    assert run["state"] == "PARTIAL" and "unavailable" in run["answer"]["text"]


def test_unknown_airport_is_an_answer_not_an_error(client):
    run = ask(client, session(client), "Long-haul at ZZZ",
              tool_request={"tool": "long_haul", "args": {"airport": "ZZZ"}})
    assert run["state"] == "COMPLETED" and run["answer"]["status"] == "clarification"


def test_idempotency(client, model):
    sid = session(client)
    body = {"message": "Long-haul share at ANC", "idempotency_key": "k1", "tool_request": TOOL}
    first = client.post(f"/api/sessions/{sid}/runs", json=body)
    again = client.post(f"/api/sessions/{sid}/runs", json=body)
    assert first.status_code == again.status_code == 202
    assert first.json()["run_id"] == again.json()["run_id"]
    other_message = client.post(f"/api/sessions/{sid}/runs", json={**body, "message": "Something else"})
    assert other_message.status_code == 409 and isinstance(other_message.json()["detail"], str)
    other_args = {**body, "tool_request": {"tool": "long_haul", "args": {"airport": "ANC", "threshold_miles": 2500}}}
    assert client.post(f"/api/sessions/{sid}/runs", json=other_args).status_code == 409
    ask(client, sid, "Long-haul share at ANC", idempotency_key="k2", tool_request=TOOL)


@pytest.mark.parametrize("body", [
    {"message": ""}, {"message": "   "}, {"message": "x" * 2001}, {},
    {"message": "q", "tool_request": {"tool": "long_haul", "args": {"airport": "ANC", "threshold_miles": 0}}},
    {"message": "q", "tool_request": {"tool": "long_haul", "args": {"airport": "ANC", "threshold_miles": 12001}}},
    {"message": "q", "tool_request": {"tool": "compare", "args": {"airports": ["LAX"]}}},
    {"message": "q", "tool_request": {"tool": "sql", "args": {}}},
    {"message": "q", "tool_request": {"tool": "query", "args": {"subject": "delays"}}},
    {"message": "q", "tool_request": {"tool": "query", "args": {
        "subject": "core.airport", "dimensions": ["airport"], "metrics": ["flights"]}}},
])
def test_invalid_input_is_422(client, body):
    response = client.post(f"/api/sessions/{session(client)}/runs", json=body)
    assert response.status_code == 422 and isinstance(response.json()["detail"], str)


def test_unknown_ids_and_bad_headers(client):
    missing = uuid4()
    assert client.get(f"/api/runs/{missing}").status_code == 404
    assert client.get(f"/api/runs/{missing}/events").status_code == 404
    assert client.get(f"/api/sessions/{missing}/messages").status_code == 404
    assert client.post(f"/api/sessions/{missing}/runs", json={"message": "q"}).status_code == 404
    assert client.get("/api/runs/not-a-uuid").status_code == 422
    run = ask(client, session(client), "Long-haul at ANC", tool_request=TOOL)
    response = client.get(f"/api/runs/{run['run_id']}/events", headers={"Last-Event-ID": "-1"})
    assert response.status_code == 422


def test_airports_and_status(client):
    found = client.get("/api/airports", params={"search": "anchorage"}).json()["airports"]
    assert "ANC" in {a["code"] for a in found}
    assert client.get("/api/airports", params={"region": "Atlantis"}).status_code == 422
    status = client.get("/api/data/status").json()
    assert status["snapshot_id"] and status["coverage"] and status["model_available"] is True


def test_cors_allows_only_the_frontend(client):
    def preflight(origin):
        return client.options("/api/sessions", headers={"Origin": origin, "Access-Control-Request-Method": "POST"})
    allowed = preflight(Settings().frontend_origin)
    assert allowed.headers.get("access-control-allow-origin") == Settings().frontend_origin
    assert "access-control-allow-origin" not in preflight("https://evil.example").headers


def test_interrupted_runs_are_failed_at_startup(client, engine):
    store = RunStore(engine)
    sid = session(client)
    run_id, _, _ = store.create_run(UUID(sid), "q", None, "f", {})
    assert store.fail_interrupted() >= 1
    stream = events(client, str(run_id))
    assert client.get(f"/api/runs/{run_id}").json()["state"] == "FAILED"
    assert stream[-1]["event_type"] == "request.failed"


def test_database_down_is_503_without_internals():
    settings = Settings(database_url="postgresql+psycopg://nobody:secret@127.0.0.1:1/none")
    client = TestClient(create_app(settings, build_services(settings)))
    response = client.post("/api/sessions")
    assert response.status_code == 503 and response.json() == {"detail": "Database unavailable"}
    assert client.get("/health").json() == {"status": "ok"}
