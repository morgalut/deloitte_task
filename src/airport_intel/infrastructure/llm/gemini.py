"""LLMProvider on the Gemini Interactions API (google-genai 3.x)."""
from __future__ import annotations

from google import genai
from google.genai import types
from pydantic import BaseModel, SecretStr, ValidationError

from airport_intel.application.ports import LLMError, LLMReply


class GeminiProvider:
    def __init__(self, api_key: SecretStr, model: str, client: genai.Client | None = None):
        self.model = model
        # Retries are done by the agent, where each attempt is counted and visible as an event.
        self._client = client or genai.Client(
            api_key=api_key.get_secret_value(),
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)))

    def generate[T: BaseModel](self, *, system: str, prompt: str, schema: type[T], max_output_tokens: int,
                               timeout_s: float) -> LLMReply[T]:
        try:
            reply = self._client.interactions.create(
                model=self.model, input=prompt, system_instruction=system, store=False,
                response_format={"type": "text", "mime_type": "application/json",
                                 "schema": schema.model_json_schema()},
                generation_config={"max_output_tokens": max_output_tokens, "thinking_level": "low"},
                timeout=timeout_s, automatic_continuation=False)
        except Exception as e:  # the SDK raises from several unrelated class hierarchies
            raise _translate(e) from e
        usage = reply.usage
        tokens = {"input_tokens": usage.total_input_tokens if usage else None,
                  "output_tokens": _sum(usage.total_output_tokens, usage.total_thought_tokens)
                  if usage else None}
        if reply.status != "completed":
            raise LLMError(f"status_{reply.status}", **tokens)
        try:
            return LLMReply(schema.model_validate_json(reply.output_text or ""), **tokens)
        except ValidationError as e:
            raise LLMError("invalid_output", **tokens) from e


def _sum(output: int | None, thought: int | None) -> int | None:
    """Thinking tokens are reported apart from the visible output but are generated tokens too."""
    return None if output is None else output + (thought or 0)


def _translate(e: Exception) -> LLMError:
    code = getattr(e, "status_code", None) or getattr(e, "code", None)
    if isinstance(code, int):
        return LLMError({401: "auth", 403: "auth", 404: "model_not_found", 429: "rate_limited"}
                        .get(code, f"http_{code}"), retryable=code >= 500)
    return LLMError("timeout" if "timeout" in type(e).__name__.lower() else "connection", retryable=True)
