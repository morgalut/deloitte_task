"""Model calls of one run: hard limits, one fallback model, one event pair per attempt."""
from __future__ import annotations

import contextvars
import logging
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from pydantic import BaseModel

from airport_intel.application.ports import LLMError, LLMProvider

log = logging.getLogger(__name__)
# SDK timeouts apply to each network phase, so the wall-clock limit is enforced by not waiting longer here.
_CALLS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="llm")
# Another model has its own quota and availability.
OTHER_MODEL_MAY_WORK = {"rate_limited", "model_not_found"}


@dataclass(frozen=True)
class Limits:
    calls: int = 5  # plan and answer, each with a fallback, plus one repair
    tokens: int = 30_000
    output_tokens: int = 2048  # per call, includes thinking
    call_seconds: float = 4  # main model: fail over quickly when it is slow or overloaded
    fallback_call_seconds: float = 8  # later models, still bounded by what is left of run_seconds
    run_seconds: float = 28


class BoundedLLM:
    def __init__(self, providers: Sequence[LLMProvider], emit: Callable, limits: Limits | None = None):
        self._providers = list(providers)
        self._main = self._providers[0] if self._providers else None
        self._emit = emit
        self._limits = limits or Limits()
        self._deadline = time.monotonic() + self._limits.run_seconds
        self._calls = self._tokens = 0

    def generate[T: BaseModel](self, stage: str, *, system: str, prompt: str, schema: type[T]) -> T:
        error = LLMError("no_api_key")
        for provider in list(self._providers):
            try:
                return self._attempt(provider, stage, system, prompt, schema)
            except LLMError as e:
                error = e
                if not (e.retryable or e.reason in OTHER_MODEL_MAY_WORK):
                    break
                # Not tried again in this run: waiting for the same failure twice helps nobody.
                if len(self._providers) > 1:
                    self._providers.remove(provider)
        raise error

    def _attempt[T: BaseModel](self, provider: LLMProvider, stage: str, system: str, prompt: str,
                               schema: type[T]) -> T:
        limits = self._limits
        estimate = (len(system) + len(prompt)) // 3
        limit = limits.call_seconds if provider is self._main else limits.fallback_call_seconds
        seconds = min(limit, self._deadline - time.monotonic())
        if (self._calls >= limits.calls or seconds < min(1, limit)
                or self._tokens + estimate + limits.output_tokens > limits.tokens):
            raise LLMError("run_limit_reached")
        self._calls += 1
        self._emit("llm.started", stage, "started",
                   payload={"model": provider.model, "input_tokens": None, "output_tokens": None})
        started = time.monotonic()
        label = f"stage={stage} model={provider.model} schema={schema.__name__}"

        def model_call():
            # A named function, so a traceback or thread dump of the pool shows which call this is.
            return provider.generate(system=system, prompt=prompt, schema=schema,
                                     max_output_tokens=limits.output_tokens, timeout_s=seconds)

        log.info("llm call started   %s limit=%.1fs prompt_chars=%d", label, seconds, len(system) + len(prompt))
        # The provider stops its own request after timeout_s; this wait is only a backstop, and
        # cancel() only drops a call still queued in the pool.
        # In a copy of this thread's context, so the call's trace span nests under the run's span.
        call = _CALLS.submit(contextvars.copy_context().run, model_call)
        try:
            reply = call.result(seconds + 0.5)
        except Exception as e:
            call.cancel()
            error = e if isinstance(e, LLMError) else LLMError(
                "timeout" if isinstance(e, TimeoutError) else "internal", retryable=True)
            log.warning("llm call failed    %s after=%.2fs reason=%s retryable=%s", label,
                        time.monotonic() - started, error.reason, error.retryable,
                        exc_info=not isinstance(e, LLMError | TimeoutError))
            self._finish("llm.failed", "failed", provider, stage, started, estimate, error,
                         reason=error.reason)
            raise error from e
        log.info("llm call completed %s after=%.2fs input_tokens=%s output_tokens=%s", label,
                 time.monotonic() - started, reply.input_tokens, reply.output_tokens)
        self._finish("llm.completed", "ok", provider, stage, started, estimate, reply)
        return reply.value

    def _finish(self, event: str, status: str, provider: LLMProvider, stage: str, started: float,
                estimate: int, usage, **extra) -> None:
        self._tokens += (estimate if usage.input_tokens is None else usage.input_tokens)
        # Unknown output (None) is not zero: count the whole allowance; the event still reports None.
        self._tokens += (self._limits.output_tokens if usage.output_tokens is None
                         else usage.output_tokens)
        self._emit(event, stage, status, duration_ms=round((time.monotonic() - started) * 1000),
                   payload={"model": provider.model, "input_tokens": usage.input_tokens,
                            "output_tokens": usage.output_tokens, **extra})
