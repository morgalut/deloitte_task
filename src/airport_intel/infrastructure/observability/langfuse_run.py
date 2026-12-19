"""One Langfuse trace per run: a root "question" span, child spans for plan / tool / check, and the
model generations of traced.py nested under it. Tracing never changes or fails a run.

The root is opened with start_as_current_observation, so it is the current OpenTelemetry span of the run
thread: every observation started while it is open (also in the model-call thread, which runs in a copied
context) becomes its child, and propagate_attributes puts session_id, run_id and trace name on all of them.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from contextlib import ExitStack
from contextvars import ContextVar
from typing import Any

log = logging.getLogger(__name__)
# The trace of the run this thread works on; traced.py reads it to tag each generation.
current_run: ContextVar[RunTrace | None] = ContextVar("current_run", default=None)


def _propagate_attributes(**kwargs):
    from langfuse import propagate_attributes
    return propagate_attributes(**kwargs)


class RunTrace:
    """Used as `with RunTrace(...) as trace:` around one run. With `client=None` every method does nothing."""

    def __init__(self, client: Any | None, *, run_id: str, session_id: str, question: str, direct: bool,
                 models: list[str]):
        self._client = client
        self._question = question
        self._models = models
        self._meta: dict[str, Any] = {
            "run_id": run_id, "direct": direct, "models": models,
            "environment": os.getenv("LANGFUSE_TRACING_ENVIRONMENT", "default")}
        self._session_id = session_id
        self._stack: ExitStack | None = None
        self._root: Any = None
        self._token = None
        self._tool: Any = None
        self._attempts: dict[str, int] = {}
        self._pending: dict[str, Any] = {}
        self.trace_id: str | None = None

    def __enter__(self) -> RunTrace:
        return self.open()

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    def open(self) -> RunTrace:
        """Opens the root span in this thread's context; on any Langfuse error the trace stays a no-op."""
        if self._client is None:
            return self
        stack = ExitStack()
        try:
            self._root = stack.enter_context(self._client.start_as_current_observation(
                name="question", as_type="span", input=self._question, metadata=self._meta))
            stack.enter_context(_propagate_attributes(
                session_id=self._session_id, trace_name="question",
                metadata={"run_id": self._meta["run_id"], "direct": str(self._meta["direct"]).lower()}))
            self.trace_id = getattr(self._root, "trace_id", None)
            self._stack = stack
            self._token = current_run.set(self)
        except Exception:
            log.warning("langfuse: could not open the run trace", exc_info=True)
            self._close(stack)
            self._root = None
        return self

    def close(self) -> None:
        """Ends the root span (in the thread that opened it). Never raises."""
        if self._token is not None:
            current_run.reset(self._token)
            self._token = None
        if self._tool is not None:  # the run failed inside the tool
            self._safe(lambda: self._tool.update(level="ERROR", status_message="run failed").end())
            self._tool = None
        if self._stack is not None:
            self._close(self._stack)
            self._stack = None
        self._root = None

    @staticmethod
    def _close(stack: ExitStack) -> None:
        try:
            stack.close()
        except Exception:
            log.warning("langfuse: could not close the run trace", exc_info=True)

    def wrap(self, emit: Callable) -> Callable:
        """The run's event writer, also recording each event in Langfuse; the stored events are unchanged."""
        if self._root is None:
            return emit

        def traced_emit(event_type: str, stage: str, status: str = "ok", *, duration_ms: int | None = None,
                        payload: dict[str, Any] | None = None) -> None:
            emit(event_type, stage, status, duration_ms=duration_ms, payload=payload)
            self._safe(lambda: self._on_event(event_type, stage, status, duration_ms, payload or {}))
        return traced_emit

    def finish(self, run_state: str, answer: Any) -> None:
        """The root's output: a short answer summary, never the result table."""
        if self._root is None:
            return

        def record():
            result = getattr(answer, "result", None)
            output = {"state": run_state, "status": answer.status, "text_source": answer.text_source,
                      "summary": result.summary if result is not None else answer.text[:1000]}
            level = {"level": "ERROR", "status_message": "run failed"} if run_state == "FAILED" else {}
            self._root.update(output=output, metadata=self._meta, **level)
        self._safe(record)

    def generation_metadata(self, model: str) -> dict[str, Any]:
        """Stage, attempt and retry/fallback of the model call that is about to start."""
        if not self._pending:
            return {}
        return {**self._pending, "fallback": bool(self._models) and model != self._models[0]}

    def _on_event(self, event_type: str, stage: str, status: str, duration_ms: int | None,
                  payload: dict[str, Any]) -> None:
        if event_type == "llm.started":
            attempt = self._attempts[stage] = self._attempts.get(stage, 0) + 1
            self._pending = {"stage": stage, "attempt": attempt, "retry": attempt > 1, "run_id": self._meta["run_id"]}
        elif event_type == "context.resolved":
            self._meta["snapshot_id"] = payload.get("snapshot_id")
            self._root.update(metadata=self._meta)
        elif event_type == "plan.created":
            self._meta["intent"] = payload.get("intent")
            self._root.update(metadata=self._meta)
            self._span("plan", output=payload, metadata={"source": payload.get("source")})
        elif event_type == "tool.started":
            self._tool = self._client.start_observation(name=stage, as_type="tool", input=payload,
                                                        metadata={"intent": stage})
        elif event_type in ("tool.completed", "tool.failed") and self._tool is not None:
            tool, self._tool = self._tool, None
            failed = event_type == "tool.failed"
            fields = {"level": "ERROR", "status_message": payload.get("reason")} if failed else {}
            tool.update(output=payload, metadata={"intent": stage, "duration_ms": duration_ms,
                                                  "result_status": payload.get("result_status", "failed")},
                        **fields).end()
        elif event_type == "answer.validated":
            accepted = status == "ok"
            meta = {"accepted": accepted, "text_source": payload.get("text_source"),
                    "rejected_claims": payload.get("unsupported", 0)}
            if not accepted:
                meta["will_retry"] = payload.get("will_retry")
            self._span("check", output=meta,
                       **({} if accepted else {"level": "WARNING", "status_message": "unsupported claims"}))

    def _span(self, name: str, **fields) -> None:
        self._client.start_observation(name=name, as_type="span").update(**fields).end()

    @staticmethod
    def _safe(action: Callable[[], Any]) -> None:
        try:
            action()
        except Exception:
            log.warning("langfuse: could not record a run event", exc_info=True)
