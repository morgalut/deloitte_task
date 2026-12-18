"""Model calls are traced to Langfuse and logged in a readable form; tracing never changes the result."""
import logging

import pytest
from pydantic import BaseModel, SecretStr

from airport_intel.agent.llm import BoundedLLM
from airport_intel.application.ports import LLMError, LLMReply
from airport_intel.infrastructure.llm.traced import TracedProvider, langfuse_client


class Answer(BaseModel):
    text: str


class FakeGeneration:
    def __init__(self, **start):
        self.start, self.fields, self.ended = start, {}, False

    def update(self, **fields):
        self.fields.update(fields)
        return self

    def end(self):
        self.ended = True
        return self


class FakeLangfuse:
    def __init__(self, broken=False):
        self.generations, self.broken = [], broken

    def start_observation(self, **kwargs):
        if self.broken:
            raise RuntimeError("langfuse down")
        self.generations.append(FakeGeneration(**kwargs))
        return self.generations[-1]


class Model:
    def __init__(self, result):
        self.model, self.result = "m-1", result

    def generate(self, *, system, prompt, schema, max_output_tokens, timeout_s):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def call(provider):
    return provider.generate(system="sys", prompt="question", schema=Answer, max_output_tokens=100, timeout_s=3)


def test_success_is_recorded_as_a_generation():
    langfuse = FakeLangfuse()
    reply = call(TracedProvider(Model(LLMReply(Answer(text="hi"), 12, 5)), langfuse))
    assert reply.value.text == "hi"
    [g] = langfuse.generations
    assert g.start["name"] == "Answer" and g.start["as_type"] == "generation" and g.start["model"] == "m-1"
    assert g.start["input"] == {"system": "sys", "prompt": "question"}
    assert g.fields["output"] == {"text": "hi"} and g.fields["usage_details"] == {"input": 12, "output": 5}
    assert g.ended


def test_failure_is_recorded_with_its_reason_and_reraised():
    langfuse = FakeLangfuse()
    with pytest.raises(LLMError) as e:
        call(TracedProvider(Model(LLMError("timeout", retryable=True)), langfuse))
    assert e.value.reason == "timeout"
    [g] = langfuse.generations
    assert g.fields["level"] == "ERROR" and g.fields["status_message"] == "timeout (retryable=True)" and g.ended


def test_broken_langfuse_does_not_fail_the_call():
    reply = call(TracedProvider(Model(LLMReply(Answer(text="hi"), None, None)), FakeLangfuse(broken=True)))
    assert reply.value.text == "hi"


def test_tracing_is_off_without_both_keys():
    assert langfuse_client(None, None, "http://x") is None
    assert langfuse_client("pk", None, "http://x") is None
    assert langfuse_client(None, SecretStr("sk"), "http://x") is None


def test_bounded_llm_logs_each_call_in_one_readable_line(caplog):
    caplog.set_level(logging.INFO, logger="airport_intel.agent.llm")
    llm = BoundedLLM([Model(LLMReply(Answer(text="hi"), 12, 5))], lambda *a, **k: None)
    llm.generate("plan", system="sys", prompt="question", schema=Answer)
    started, completed = [r.getMessage() for r in caplog.records]
    assert started.startswith("llm call started   stage=plan model=m-1 schema=Answer limit=")
    assert completed.startswith("llm call completed stage=plan model=m-1 schema=Answer after=")
    assert completed.endswith("input_tokens=12 output_tokens=5")


def test_bounded_llm_logs_a_failure_with_its_reason(caplog):
    caplog.set_level(logging.INFO, logger="airport_intel.agent.llm")
    llm = BoundedLLM([Model(LLMError("rate_limited"))], lambda *a, **k: None)
    with pytest.raises(LLMError):
        llm.generate("answer", system="sys", prompt="question", schema=Answer)
    failed = caplog.records[-1]
    assert failed.levelno == logging.WARNING
    assert "stage=answer model=m-1" in failed.getMessage()
    assert failed.getMessage().endswith("reason=rate_limited retryable=False")
