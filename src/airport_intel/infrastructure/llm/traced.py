"""Records every model call as a Langfuse generation: prompt, reply, model, tokens, time, error."""
from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, SecretStr

from airport_intel.application.ports import LLMError, LLMProvider, LLMReply
from airport_intel.infrastructure.observability.langfuse_run import current_run

log = logging.getLogger(__name__)


def langfuse_client(public_key: str | None, secret_key: SecretStr | None, base_url: str) -> Any | None:
    """A Langfuse client when both keys are set, else None (tracing off, nothing leaves the process)."""
    if not (public_key and secret_key):
        return None
    from langfuse import Langfuse
    return Langfuse(public_key=public_key, secret_key=secret_key.get_secret_value(), base_url=base_url)


class TracedProvider:
    """Wraps an LLMProvider; the call and its result are unchanged, and tracing errors never fail it.

    In Langfuse each call shows up as a generation named after the reply schema (e.g. "Plan"), with
    the system prompt and prompt as input, the parsed reply as output, token usage, and level ERROR
    plus the reason (timeout, rate_limited, invalid_output, ...) when it failed.
    """

    def __init__(self, inner: LLMProvider, langfuse: Any):
        self._inner = inner
        self._langfuse = langfuse
        self.model = inner.model

    def generate[T: BaseModel](self, *, system: str, prompt: str, schema: type[T], max_output_tokens: int,
                               timeout_s: float) -> LLMReply[T]:
        generation = self._start(schema.__name__, system, prompt, max_output_tokens, timeout_s)
        try:
            reply = self._inner.generate(system=system, prompt=prompt, schema=schema,
                                         max_output_tokens=max_output_tokens, timeout_s=timeout_s)
        except LLMError as e:
            self._end(generation, level="ERROR", status_message=f"{e.reason} (retryable={e.retryable})",
                      usage_details=_usage(e.input_tokens, e.output_tokens))
            raise
        except Exception as e:
            self._end(generation, level="ERROR", status_message=f"{type(e).__name__}: {str(e)[:300]}")
            raise
        self._end(generation, output=reply.value.model_dump(mode="json"),
                  usage_details=_usage(reply.input_tokens, reply.output_tokens))
        return reply

    def _start(self, name: str, system: str, prompt: str, max_output_tokens: int, timeout_s: float):
        try:
            # Inside a run this becomes a child of its "question" span (the current span, also in the
            # model-call thread), tagged with stage, attempt and retry/fallback.
            run = current_run.get()
            return self._langfuse.start_observation(
                name=name, as_type="generation", model=self.model,
                input={"system": system, "prompt": prompt},
                metadata=run.generation_metadata(self.model) if run is not None else None,
                model_parameters={"max_output_tokens": max_output_tokens, "timeout_s": round(timeout_s, 2)})
        except Exception:
            log.warning("langfuse: could not start a generation for %s", name, exc_info=True)
            return None

    @staticmethod
    def _end(generation, **fields) -> None:
        if generation is None:
            return
        try:
            generation.update(**{k: v for k, v in fields.items() if v is not None}).end()
        except Exception:
            log.warning("langfuse: could not record a generation", exc_info=True)


def _usage(input_tokens: int | None, output_tokens: int | None) -> dict[str, int] | None:
    """Only reported counts: an unknown count is left out, never sent as 0. Thinking tokens are already
    part of `output` (the Gemini adapter adds them), so they are not sent again."""
    usage = {k: v for k, v in (("input", input_tokens), ("output", output_tokens)) if v is not None}
    return usage or None
