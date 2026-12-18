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
from threading import BoundedSemaphore, Lock
from uuid import UUID

from sqlalchemy import create_engine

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

log = logging.getLogger(__name__)
WORKERS, MAX_PENDING = 4, 32
RUN_STATE = {"partial": "PARTIAL", "insufficient_data": "PARTIAL", "error": "PARTIAL"}
FAILED_TEXT = "Something went wrong while answering this question. Please try again."


class Busy(Exception):
    pass


class Services:
    def __init__(self, store: RunStore, repo: AnalyticsRepository, llms: Sequence[LLMProvider],
                 limits: Limits | None = None):
        self.store, self.repo, self.llms, self.limits = store, repo, list(llms), limits
        self._graph = build_graph()
        self._pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="run")
        self._slots = BoundedSemaphore(MAX_PENDING)
        # Runs of one session execute one after another, in the order they were asked: each one reads the
        # context the previous one left.
        self._queues: dict[UUID, deque[Callable[[], None]]] = {}
        self._lock = Lock()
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

    def _enqueue(self, session_id: UUID, job: Callable[[], None]) -> None:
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
            try:
                job()  # never raises: _work catches and records its own failures
            finally:
                self._slots.release()
                with self._lock:
                    queue = self._queues[session_id]
                    queue.popleft()
                    more = bool(queue)
                    if not more:
                        del self._queues[session_id]

    def _work(self, run_id: UUID, session_id: UUID, message: str, plan: Plan | None) -> None:
        started = time.monotonic()
        final: dict = {}
        try:
            self.store.mark_running(run_id)
            emit = partial(self.store.append, run_id)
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
        try:
            self.store.finish(run_id, run_state, answer, next_plan=final.get("next_plan"),
                              forget_plan=bool(final.get("forget_plan")),
                              duration_ms=round((time.monotonic() - started) * 1000))
        except Exception:  # the run stays open and is marked FAILED at the next start
            log.exception("run %s could not be saved", run_id)

    def close(self) -> None:
        with self._lock:
            self._closed = True
        # Accepted sessions must drain; cancellation would strand queued runs in STARTED.
        self._pool.shutdown(wait=True)
        # Only now is this process no longer an owner of open runs.
        self.store.stop_heartbeat()


def build_services(settings: Settings) -> Services:
    connect = {"connect_timeout": 5, "options": "-c statement_timeout=15000"}
    engine = create_engine(settings.database_url, pool_pre_ping=True, pool_timeout=10, connect_args=connect)
    # Analytics reads use the airport_reader role (SELECT only, migration 0004); read-only stays on as well.
    reader = create_engine(settings.database_readonly_url, pool_pre_ping=True, pool_timeout=10, connect_args={
        **connect, "options": connect["options"] + " -c default_transaction_read_only=on"})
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
    return Services(RunStore(engine), PostgresAnalyticsRepository(reader), llms, limits)
