"""The only composition root: builds the concrete objects and runs questions in background workers."""
from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import BoundedSemaphore, Condition, Lock
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, create_engine, event

from airport_intel.agent.graph import build_graph
from airport_intel.agent.llm import BoundedLLM, Limits
from airport_intel.agent.plan import Plan
from airport_intel.agent.state import RunContext
from airport_intel.application.ports import AnalyticsRepository, LLMProvider
from airport_intel.config import Settings
from airport_intel.domain.answer import Answer
from airport_intel.infrastructure.database.postgres_repository import PostgresAnalyticsRepository
from airport_intel.infrastructure.events.run_store import RunStore
from airport_intel.infrastructure.llm.gemini import GeminiProvider
from airport_intel.infrastructure.llm.traced import TracedProvider, langfuse_client
from airport_intel.infrastructure.observability.langfuse_run import RunTrace

log = logging.getLogger(__name__)
WORKERS, MAX_PENDING = 4, 32
RUN_STATE = {"partial": "PARTIAL", "insufficient_data": "PARTIAL", "error": "PARTIAL"}
FAILED_TEXT = "Something went wrong while answering this question. Please try again."
FINISH_RETRY_DELAYS = (0.1, 0.5)


class Busy(Exception):
    pass


class Services:
    def __init__(self, store: RunStore, repo: AnalyticsRepository, llms: Sequence[LLMProvider],
                 limits: Limits | None = None, langfuse: Any | None = None):
        self.store, self.repo, self.llms, self.limits = store, repo, list(llms), limits
        self.langfuse = langfuse  # None: runs are not traced
        self._graph = build_graph()
        self._pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="run")
        self._slots = BoundedSemaphore(MAX_PENDING)
        # Runs of one session execute one after another, in the order they were asked: each one reads the
        # context the previous one left.
        self._queues: dict[UUID, deque[Callable[[], bool]]] = {}
        self._lock = Lock()
        self._idle = Condition(self._lock)
        self._closed = False

    @property
    def model_available(self) -> bool:
        return bool(self.llms)

    def start_run(self, session_id: UUID, message: str, key: str | None,
                  plan: Plan | None) -> tuple[UUID, str]:
        if not self._slots.acquire(blocking=False):
            raise Busy
        try:
            request = {"message": message, "tool_request": plan.model_dump(mode="json") if plan else None}
            fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
            # Keep creation and enqueueing in the same order, even for simultaneous HTTP requests.
            with self._lock:
                if self._closed:
                    raise Busy
                run_id, state, created = self.store.create_run(
                    session_id, message, key, fingerprint, {"source": "tool_request" if plan else "question"})
                if created:
                    self._enqueue(session_id, partial(self._work, run_id, session_id, message, plan))
        except BaseException:
            self._slots.release()
            raise
        if not created:
            self._slots.release()
        return run_id, state

    def _enqueue(self, session_id: UUID, job: Callable[[], bool]) -> None:
        """Called with _lock held; workers take the same lock before reading the queue."""

        queue = self._queues.setdefault(session_id, deque())
        queue.append(job)
        if len(queue) == 1:
            try:
                self._pool.submit(self._drain, session_id)
            except BaseException:
                del self._queues[session_id]
                raise

    def _drain(self, session_id: UUID) -> None:
        more = True
        while more:
            with self._lock:
                job = self._queues[session_id][0]
            if not job():
                # A predecessor may be queued on another server. Yield this worker so waiting
                # follow-ups cannot occupy every worker and starve the earlier requests.
                time.sleep(0.1)
                self._pool.submit(self._drain, session_id)
                return
            self._slots.release()
            with self._idle:
                queue = self._queues[session_id]
                queue.popleft()
                more = bool(queue)
                if not more:
                    del self._queues[session_id]
                    self._idle.notify_all()

    def _work(self, run_id: UUID, session_id: UUID, message: str, plan: Plan | None) -> bool:
        started = time.monotonic()
        final: dict = {}
        trace: RunTrace | None = None
        try:
            turn = self.store.claim_run(run_id, session_id)
            if turn == "waiting":
                return False
            if turn == "finished":
                return True
            trace = self._open_trace(run_id, session_id, message, plan)
            emit = trace.wrap(partial(self.store.append, run_id))
            state = {"run_id": str(run_id), "session_id": str(session_id), "question": message,
                     "direct": plan is not None, "previous_plan": self.store.last_plan(session_id),
                     "notes": []}
            if plan:
                state["plan"] = plan
            final = self._graph.invoke(
                state, context=RunContext(self.repo, BoundedLLM(self.llms, emit, self.limits), emit))
            answer = final["answer"]
            run_state = RUN_STATE.get(answer.status, "COMPLETED")
        except Exception:
            log.exception("run %s failed", run_id)
            run_state, final = "FAILED", {}
            answer = Answer(run_id=str(run_id), session_id=str(session_id), snapshot_id=None, status="error",
                            text=FAILED_TEXT, text_source="deterministic")
        if trace is not None:  # neither call raises
            trace.finish(run_state, answer)
            trace.close()
        save = {"next_plan": final.get("next_plan"), "forget_plan": bool(final.get("forget_plan")),
                "duration_ms": round((time.monotonic() - started) * 1000)}
        for attempt in range(len(FINISH_RETRY_DELAYS) + 1):
            try:
                self.store.finish(run_id, run_state, answer, **save)
                return True
            except Exception:
                log.warning("run %s result save failed (attempt %d)", run_id, attempt + 1)
                if attempt < len(FINISH_RETRY_DELAYS):
                    time.sleep(FINISH_RETRY_DELAYS[attempt])
        # A live owner is deliberately excluded from dead-owner cleanup. Keep its unsaved results
        # explicitly so the heartbeat can retry them after the database recovers, without a restart.
        self.store.defer_finish(run_id, run_state, answer, **save)
        return True

    def close(self) -> None:
        with self._idle:
            self._closed = True
            while self._queues:
                self._idle.wait()
        # Accepted sessions must drain; cancellation would strand queued runs in STARTED.
        self._pool.shutdown(wait=True)
        # Only now is this process no longer an owner of open runs.
        self.store.stop_heartbeat()
        self._flush_traces()

    def _open_trace(self, run_id: UUID, session_id: UUID, message: str, plan: Plan | None) -> RunTrace:
        """The run's Langfuse trace (a no-op without keys); its id is kept on the run. Never raises."""
        trace = RunTrace(self.langfuse, run_id=str(run_id), session_id=str(session_id), question=message,
                         direct=plan is not None, models=[llm.model for llm in self.llms]).open()
        if trace.trace_id:
            try:
                self.store.set_trace_id(run_id, trace.trace_id)
            except Exception:
                log.warning("run %s: could not save its trace id", run_id)
        return trace

    def _flush_traces(self) -> None:
        if self.langfuse is not None:
            try:
                self.langfuse.flush()
            except Exception:
                log.warning("langfuse: could not flush traces at shutdown")


def _engine(url: str, *, timeout_s: int, read_only: bool) -> Engine:
    engine = create_engine(url, pool_size=3, max_overflow=2, pool_pre_ping=True, pool_timeout=10,
                           connect_args={"connect_timeout": 5})

    # Set with SQL and not as a startup option: a connection pooler such as Supabase's may drop those.
    @event.listens_for(engine, "connect")
    def limits(connection, _) -> None:
        connection.execute(f"SET statement_timeout = '{timeout_s}s'")
        connection.execute(f"SET default_transaction_read_only = {'on' if read_only else 'off'}")
        # Postgres expects few rows behind the monthly views and then compares every flight with every airport,
        # which takes 25 s on a small server. Without this step it picks a hash join (2 s). Results are the same.
        connection.execute("SET enable_material = off")
        connection.commit()

    return engine


def build_services(settings: Settings) -> Services:
    engine = _engine(settings.database_url, timeout_s=settings.database_timeout_seconds, read_only=False)
    # Analytics reads use the airport_reader role (SELECT only, migration 0004); read-only stays on as well.
    reader = _engine(settings.database_readonly_url, timeout_s=settings.database_timeout_seconds, read_only=True)
    # Structured queries use airport_query, which can read three views and nothing else (migration 0007).
    query = _engine(settings.database_query_url, timeout_s=settings.query_timeout_seconds, read_only=True)
    llms = []
    if settings.gemini_api_key:
        models = dict.fromkeys(m for m in (settings.gemini_model, settings.gemini_fallback_model) if m)
        llms = [GeminiProvider(settings.gemini_api_key, m) for m in models]
    langfuse = langfuse_client(settings.langfuse_public_key, settings.langfuse_secret_key,
                               settings.langfuse_base_url)
    if langfuse is not None:
        llms = [TracedProvider(llm, langfuse) for llm in llms]
    log.info("llm models=%s langfuse=%s", [llm.model for llm in llms] or "none",
             "on" if langfuse is not None else "off")
    limits = Limits(call_seconds=settings.gemini_call_seconds,
                    fallback_call_seconds=settings.gemini_fallback_call_seconds,
                    run_seconds=settings.gemini_run_seconds)
    return Services(RunStore(engine), PostgresAnalyticsRepository(reader, query), llms, limits, langfuse)
