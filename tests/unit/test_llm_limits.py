"""Per-call time limits: the main model gets a short limit, the fallback a longer one, the run a total."""
import time

import pytest
from pydantic import BaseModel

from airport_intel.agent.llm import BoundedLLM, Limits
from airport_intel.application.ports import LLMError, LLMReply
from airport_intel.config import Settings


class Reply(BaseModel):
    text: str


class SlowModel:
    """Sleeps `delay` seconds, then answers; records the timeout_s of every call."""

    def __init__(self, model: str, delay: float = 0.0, error: LLMError | None = None):
        self.model, self.delay, self.error, self.timeouts = model, delay, error, []

    def generate(self, *, system, prompt, schema, max_output_tokens, timeout_s):
        self.timeouts.append(timeout_s)
        time.sleep(self.delay)
        if self.error:
            raise self.error
        return LLMReply(schema(text=self.model), input_tokens=10, output_tokens=5)


def bounded(*providers, **limits):
    events = []
    llm = BoundedLLM(providers, lambda event, *args, **kw: events.append((event, kw.get("payload"))),
                     Limits(**limits))
    return llm, events


def ask(llm):
    return llm.generate("plan", system="s", prompt="p", schema=Reply)


def test_main_gets_short_limit_and_fallback_the_longer_one():
    main = SlowModel("main", error=LLMError("rate_limited", retryable=True))
    fallback = SlowModel("fallback")
    llm, _ = bounded(main, fallback, call_seconds=0.2, fallback_call_seconds=0.5, run_seconds=5)
    assert ask(llm).text == "fallback"
    assert main.timeouts == [0.2]
    assert fallback.timeouts == [0.5]


def test_slow_main_moves_to_fallback_after_about_the_short_limit():
    main = SlowModel("main", delay=3)
    fallback = SlowModel("fallback")
    llm, events = bounded(main, fallback, call_seconds=0.2, fallback_call_seconds=1, run_seconds=5)
    started = time.monotonic()
    assert ask(llm).text == "fallback"
    elapsed = time.monotonic() - started
    # call_seconds plus the 0.5 s grace BoundedLLM waits for the SDK's own timeout.
    assert elapsed < 1.2
    failed = [p for e, p in events if e == "llm.failed"]
    assert failed and failed[0]["model"] == "main" and failed[0]["reason"] == "timeout"


def test_fallback_limit_never_exceeds_what_is_left_of_the_run():
    main = SlowModel("main", delay=3)
    fallback = SlowModel("fallback")
    llm, _ = bounded(main, fallback, call_seconds=0.2, fallback_call_seconds=10, run_seconds=2.5)
    ask(llm)
    assert len(fallback.timeouts) == 1
    assert 1 <= fallback.timeouts[0] <= 2.5 - 0.2


def test_main_keeps_short_limit_on_later_calls():
    main = SlowModel("main")
    fallback = SlowModel("fallback")
    llm, _ = bounded(main, fallback, call_seconds=0.2, fallback_call_seconds=0.5, run_seconds=5)
    ask(llm)
    ask(llm)
    assert main.timeouts == [0.2, 0.2]
    assert fallback.timeouts == []


def test_spent_run_budget_stops_further_calls():
    main = SlowModel("main", delay=3)
    fallback = SlowModel("fallback")
    llm, _ = bounded(main, fallback, call_seconds=0.3, fallback_call_seconds=0.3, run_seconds=0.4)
    with pytest.raises(LLMError) as raised:
        ask(llm)
    assert raised.value.reason == "run_limit_reached"
    assert fallback.timeouts == []


def test_settings_defaults_match_limits_defaults(monkeypatch):
    for name in ("GEMINI_CALL_SECONDS", "GEMINI_FALLBACK_CALL_SECONDS", "GEMINI_RUN_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)
    defaults = Limits()
    assert settings.gemini_call_seconds == defaults.call_seconds == 4
    assert settings.gemini_fallback_call_seconds == defaults.fallback_call_seconds == 8
    assert settings.gemini_run_seconds == defaults.run_seconds == 28


class UnreportedUsageModel:
    """Answers, or fails, without reporting token usage."""

    model = "unreported"

    def __init__(self, error: LLMError | None = None):
        self.error, self.calls = error, 0

    def generate(self, *, system, prompt, schema, max_output_tokens, timeout_s):
        self.calls += 1
        if self.error:
            raise self.error
        return LLMReply(schema(text="ok"), input_tokens=None, output_tokens=None)


def test_unknown_output_usage_counts_the_full_allowance():
    model = UnreportedUsageModel()
    llm, events = bounded(model, tokens=3000, output_tokens=2048)
    ask(llm)
    with pytest.raises(LLMError) as raised:
        ask(llm)
    assert raised.value.reason == "run_limit_reached"
    assert model.calls == 1
    completed = [p for e, p in events if e == "llm.completed"]
    assert completed == [{"model": "unreported", "input_tokens": None, "output_tokens": None}]


def test_failed_call_without_usage_counts_the_full_allowance():
    model = UnreportedUsageModel(error=LLMError("invalid_output"))
    llm, events = bounded(model, tokens=3000, output_tokens=2048)
    with pytest.raises(LLMError):
        ask(llm)
    with pytest.raises(LLMError) as raised:
        ask(llm)
    assert raised.value.reason == "run_limit_reached"
    assert model.calls == 1
    failed = [p for e, p in events if e == "llm.failed"]
    assert failed[0]["output_tokens"] is None


def test_reported_output_usage_is_counted_as_reported():
    model = SlowModel("main")  # reports 10 input and 5 output tokens
    llm, _ = bounded(model, calls=10, tokens=3000, output_tokens=2048)
    for _ in range(5):
        ask(llm)
    assert len(model.timeouts) == 5
