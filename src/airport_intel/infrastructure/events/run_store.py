"""Sessions, runs and their append-only event log. Every state change and its event share a transaction."""
from __future__ import annotations

import json
import logging
import os
import socket
from dataclasses import dataclass
from threading import Event, Lock, Thread
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, text

from airport_intel.domain.answer import Answer

TERMINAL = ("COMPLETED", "PARTIAL", "FAILED")
TERMINAL_EVENTS = ("request.completed", "request.failed")
RUN = "run_id, session_id, question, state, answer, started_at, finished_at, trace_id"
# A live server refreshes its agent.worker row every HEARTBEAT_S; an owner silent for STALE_S is presumed dead.
# STALE_S is far above one run (about 30 s), and queued runs stay safe because the beat is per process, not per run.
HEARTBEAT_S, STALE_S = 15.0, 120.0
log = logging.getLogger(__name__)


class IdempotencyConflict(Exception):
    pass


@dataclass
class PendingFinish:
    state: str
    answer: Answer
    duration_ms: int
    next_plan: dict | None
    forget_plan: bool
    attempts: int = 0


class RunStore:
    def __init__(self, engine: Engine, owner_id: UUID | None = None):
        """`owner_id` names this server process; every run it creates records it."""
        self._engine = engine
        self.owner_id = owner_id or uuid4()
        self._stop = Event()
        self._beat_lock = Lock()
        self._beating: Thread | None = None
        self._pending_lock = Lock()
        self._pending: dict[UUID, PendingFinish] = {}

    def start_heartbeat(self, interval_s: float = HEARTBEAT_S, stale_after_s: float = STALE_S) -> None:
        """Announces this process as a live owner and keeps it so, sweeping dead owners' runs on each beat.

        Never raises on a database error: the background thread retries on the next beat.
        """
        with self._beat_lock:
            if self._beating:
                return
            self._stop.clear()
            try:
                self._heartbeat()
            except Exception:
                log.warning("database unavailable; the run heartbeat will retry")
            self._beating = Thread(target=self._beat_loop, args=(interval_s, stale_after_s),
                                   name="run-heartbeat", daemon=True)
            self._beating.start()

    def stop_heartbeat(self) -> None:
        """For shutdown, after every accepted run has finished: this owner is gone."""
        with self._beat_lock:
            beating, self._beating = self._beating, None
            if not beating:
                return
            self._stop.set()
            beating.join()
        try:
            self.retry_pending_finishes()
            with self._engine.begin() as c:
                c.execute(text("DELETE FROM agent.worker WHERE owner_id = :o"), {"o": self.owner_id})
        except Exception:
            log.warning("could not remove the heartbeat of owner %s; it expires on its own", self.owner_id)

    def create_session(self) -> UUID:
        session_id = uuid4()
        with self._engine.begin() as c:
            c.execute(text("INSERT INTO agent.conversation (session_id) VALUES (:s)"), {"s": session_id})
        return session_id

    def last_plan(self, session_id: UUID) -> dict | None:
        return self._one("SELECT last_plan FROM agent.conversation WHERE session_id = :id", session_id)[0]

    def session_exists(self, session_id: UUID) -> bool:
        return self._one("SELECT 1 FROM agent.conversation WHERE session_id = :id", session_id) is not None

    def create_run(self, session_id: UUID, question: str, key: str | None, fingerprint: str,
                   payload: dict[str, Any]) -> tuple[UUID, str, bool]:
        """(run id, state, created). The same key and request return the first run instead of a new one.

        `fingerprint` identifies the whole request, message and tool arguments; the first event keeps it.
        """
        run_id = uuid4()
        with self._engine.begin() as c:
            # Allocate the identity only after taking the conversation lock. Request order is then
            # database admission order, independent of which server receives or executes the request.
            c.execute(text("SELECT session_id FROM agent.conversation WHERE session_id = :s FOR UPDATE"),
                      {"s": session_id}).one()
            if self._beating:  # fresh beat with the run: no other server can see it ownerless
                self._heartbeat(c)
            created = c.execute(text("""
                INSERT INTO agent.run (run_id, session_id, idempotency_key, question, state, owner_id, started_at)
                VALUES (:r, :s, :k, :q, 'STARTED', :o, clock_timestamp())
                ON CONFLICT (session_id, idempotency_key) DO NOTHING RETURNING run_id"""),
                                {"r": run_id, "s": session_id, "k": key, "q": question,
                                 "o": self.owner_id}).first()
            if created:
                self._insert_event(c, run_id, "request.started", "request", "started", None,
                                   {**payload, "fingerprint": fingerprint})
                return run_id, "STARTED", True
            run = c.execute(text("""
                SELECT r.run_id, r.state, e.payload ->> 'fingerprint' AS fingerprint FROM agent.run r
                JOIN observability.run_event e ON e.run_id = r.run_id AND e.sequence = 1
                WHERE r.session_id = :s AND r.idempotency_key = :k"""), {"s": session_id, "k": key}).one()
        if run.fingerprint != fingerprint:
            raise IdempotencyConflict
        return run.run_id, run.state, False

    def mark_running(self, run_id: UUID) -> None:
        with self._engine.begin() as c:
            c.execute(text("UPDATE agent.run SET state = 'RUNNING' WHERE run_id = :r AND state = 'STARTED'"),
                      {"r": run_id})

    def set_trace_id(self, run_id: UUID, trace_id: str) -> None:
        """The run's Langfuse trace, for linking from the run to its observations."""
        with self._engine.begin() as c:
            c.execute(text("UPDATE agent.run SET trace_id = :t WHERE run_id = :r"), {"t": trace_id, "r": run_id})

    def claim_run(self, run_id: UUID, session_id: UUID) -> Literal["ready", "waiting", "finished"]:
        """Only the earliest unfinished request in a conversation may start calculating.

        The transaction ends before the calculation; no database connection or row lock is held
        during model calls. finish() commits the plan before the next request can be claimed.
        """
        with self._engine.begin() as c:
            c.execute(text("SELECT session_id FROM agent.conversation WHERE session_id = :s FOR UPDATE"),
                      {"s": session_id}).one()
            run = c.execute(text("SELECT state FROM agent.run WHERE run_id = :r AND session_id = :s"),
                            {"r": run_id, "s": session_id}).one()
            if run.state in TERMINAL:
                return "finished"
            head = c.execute(text("""SELECT run_id FROM agent.run WHERE session_id = :s
                                     AND state IN ('STARTED', 'RUNNING')
                                     ORDER BY request_order LIMIT 1"""), {"s": session_id}).scalar()
            if head != run_id or run.state != "STARTED":
                return "waiting"
            claimed = c.execute(text("""UPDATE agent.run SET state = 'RUNNING'
                                        WHERE run_id = :r AND state = 'STARTED' RETURNING run_id"""),
                                {"r": run_id}).scalar()
            return "ready" if claimed is not None else "finished"

    def append(self, run_id: UUID, event_type: str, stage: str, status: str = "ok", *,
               duration_ms: int | None = None, payload: dict[str, Any] | None = None) -> None:
        with self._engine.begin() as c:
            if self._lock_open_run(c, run_id):
                self._insert_event(c, run_id, event_type, stage, status, duration_ms, payload or {})

    def finish(self, run_id: UUID, state: str, answer: Answer, *, duration_ms: int,
               next_plan: dict | None = None, forget_plan: bool = False) -> bool:
        """Final state, answer and terminal event together. A finished run is never changed again.

        The session context is replaced by `next_plan`, cleared by `forget_plan`, otherwise left as it is.
        """
        with self._engine.begin() as c:
            # Match claim_run/create_run lock ordering: conversation first, then the run.
            session_id = c.execute(text("SELECT session_id FROM agent.run WHERE run_id = :r"),
                                   {"r": run_id}).scalar()
            if session_id is None:
                return False
            c.execute(text("SELECT session_id FROM agent.conversation WHERE session_id = :s FOR UPDATE"),
                      {"s": session_id}).one()
            if not self._lock_open_run(c, run_id):
                return False
            c.execute(text("""UPDATE agent.run SET state = :state, answer = CAST(:answer AS jsonb),
                              snapshot_id = :snapshot, finished_at = now() WHERE run_id = :r"""),
                      {"state": state, "answer": answer.model_dump_json(), "snapshot": answer.snapshot_id,
                       "r": run_id})
            if next_plan is not None or forget_plan:
                c.execute(text("UPDATE agent.conversation SET last_plan = CAST(:p AS jsonb) "
                               "WHERE session_id = :s"),
                          {"p": None if forget_plan else json.dumps(next_plan), "s": answer.session_id})
            failed = state == "FAILED"
            self._insert_event(c, run_id, "request.failed" if failed else "request.completed", "request",
                               "failed" if failed else "ok", duration_ms,
                               {"state": state, "answer_status": answer.status,
                                "text_source": answer.text_source})
            return True

    def defer_finish(self, run_id: UUID, state: str, answer: Answer, *, duration_ms: int,
                     next_plan: dict | None = None, forget_plan: bool = False) -> None:
        """Keep a result whose transaction failed; the heartbeat retries while this owner is alive.

        If the process dies, fail_interrupted() recovers its open runs through the owner heartbeat.
        """
        with self._pending_lock:
            self._pending[run_id] = PendingFinish(state, answer, duration_ms, next_plan, forget_plan)

    def retry_pending_finishes(self) -> None:
        with self._pending_lock:
            pending = list(self._pending.items())
        for run_id, result in pending:
            try:
                if result.attempts >= 5:
                    # A permanently invalid result must not block every subsequent follow-up.
                    failed = Answer(run_id=str(run_id), session_id=result.answer.session_id, snapshot_id=None,
                                    status="error", text="The answer could not be saved. Please try again.",
                                    text_source="deterministic")
                    self.finish(run_id, "FAILED", failed, duration_ms=result.duration_ms)
                else:
                    self.finish(run_id, result.state, result.answer, duration_ms=result.duration_ms,
                                next_plan=result.next_plan, forget_plan=result.forget_plan)
            except Exception:
                result.attempts += 1
                log.warning("result save for run %s will be retried on the next heartbeat", run_id)
            else:
                with self._pending_lock:
                    self._pending.pop(run_id, None)

    def fail_interrupted(self, stale_after_s: float = STALE_S) -> int:
        """Fails unfinished runs that no live server owns; runs of an owner with a fresh heartbeat are kept.

        An owner is dead when its agent.worker row is missing or older than `stale_after_s`. Rows from before
        owners were recorded (owner_id NULL) count as dead once they are that old.
        """
        with self._engine.begin() as c:
            rows = c.execute(text("""
                UPDATE agent.run r SET state = 'FAILED', finished_at = now()
                WHERE r.state IN ('STARTED', 'RUNNING')
                  AND CASE WHEN r.owner_id IS NULL THEN r.started_at < now() - make_interval(secs => :stale)
                           ELSE NOT EXISTS (SELECT 1 FROM agent.worker w WHERE w.owner_id = r.owner_id
                                            AND w.heartbeat_at >= now() - make_interval(secs => :stale)) END
                RETURNING r.run_id"""), {"stale": stale_after_s}).all()
            c.execute(text("DELETE FROM agent.worker WHERE heartbeat_at < now() - make_interval(secs => :stale)"),
                      {"stale": stale_after_s})
            for (run_id,) in rows:
                self._insert_event(c, run_id, "request.failed", "request", "failed", None,
                                   {"state": "FAILED", "reason": "interrupted"})
        return len(rows)

    def get_run(self, run_id: UUID) -> dict | None:
        row = self._one(f"SELECT {RUN} FROM agent.run WHERE run_id = :id", run_id)
        return dict(row._mapping) if row else None

    def session_runs(self, session_id: UUID) -> list[dict]:
        with self._engine.connect() as c:
            rows = c.execute(text(f"SELECT {RUN} FROM agent.run WHERE session_id = :s "
                                  "ORDER BY started_at, run_id"), {"s": session_id})
            return [dict(r._mapping) for r in rows]

    def events_after(self, run_id: UUID, sequence: int) -> list[dict]:
        with self._engine.connect() as c:
            rows = c.execute(text("""SELECT event_id, run_id, sequence, event_type, stage, status, ts,
                                            duration_ms, payload FROM observability.run_event
                                     WHERE run_id = :r AND sequence > :n ORDER BY sequence"""),
                             {"r": run_id, "n": sequence})
            return [dict(r._mapping) for r in rows]

    def _heartbeat(self, c: Connection | None = None) -> None:
        if c is None:
            with self._engine.begin() as c:
                return self._heartbeat(c)
        c.execute(text("""INSERT INTO agent.worker (owner_id, hostname, pid) VALUES (:o, :h, :p)
                          ON CONFLICT (owner_id) DO UPDATE SET heartbeat_at = now()"""),
                  {"o": self.owner_id, "h": socket.gethostname(), "p": os.getpid()})

    def _beat_loop(self, interval_s: float, stale_after_s: float) -> None:
        while not self._stop.wait(interval_s):
            try:
                self._heartbeat()
                self.retry_pending_finishes()
                if count := self.fail_interrupted(stale_after_s):
                    log.warning("%d runs of servers that stopped answering were marked FAILED", count)
            except Exception:
                log.warning("run heartbeat failed; retrying in %.0f s", interval_s)

    def _one(self, sql: str, id_: UUID):
        with self._engine.connect() as c:
            return c.execute(text(sql), {"id": id_}).first()

    @staticmethod
    def _lock_open_run(c: Connection, run_id: UUID) -> bool:
        """The row lock makes the next sequence number safe and orders every writer of this run."""
        state = c.execute(text("SELECT state FROM agent.run WHERE run_id = :r FOR UPDATE"),
                          {"r": run_id}).scalar()
        return state is not None and state not in TERMINAL

    @staticmethod
    def _insert_event(c: Connection, run_id: UUID, event_type: str, stage: str, status: str,
                      duration_ms: int | None, payload: dict[str, Any]) -> None:
        c.execute(text("""
            INSERT INTO observability.run_event
              (event_id, run_id, sequence, event_type, stage, status, ts, duration_ms, payload)
            SELECT :e, :r, coalesce(max(sequence), 0) + 1, :t, :stage, :status, clock_timestamp(), :d,
                   CAST(:p AS jsonb)
            FROM observability.run_event WHERE run_id = :r"""),
                  {"e": uuid4(), "r": run_id, "t": event_type, "stage": stage, "status": status,
                   "d": duration_ms, "p": json.dumps(payload)})
