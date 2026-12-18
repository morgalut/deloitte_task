"""LLMProvider on the Gemini Interactions API (google-genai 3.x)."""
from __future__ import annotations

import _socket
import socket
import threading
import time
from collections.abc import Callable, Iterator

import httpx
from google import genai
from google.genai import types
from pydantic import BaseModel, SecretStr, ValidationError

from airport_intel.application.ports import LLMError, LLMReply

# Deadline (time.monotonic) of the generate() call running on this thread, read by the transport.
_call = threading.local()


def build_client(api_key: SecretStr, base_url: str | None = None) -> genai.Client:
    # Retries are done by the agent, where each attempt is counted and visible as an event.
    return genai.Client(
        api_key=api_key.get_secret_value(),
        http_options=types.HttpOptions(
            base_url=base_url, retry_options=types.HttpRetryOptions(attempts=1),
            httpx_client=httpx.Client(transport=_DeadlineTransport())))


class GeminiProvider:
    def __init__(self, api_key: SecretStr, model: str, client: genai.Client | None = None):
        self.model = model
        self._client = client or build_client(api_key)

    def generate[T: BaseModel](self, *, system: str, prompt: str, schema: type[T], max_output_tokens: int,
                               timeout_s: float) -> LLMReply[T]:
        deadline = time.monotonic() + timeout_s
        _call.deadline = deadline
        try:
            reply = self._client.interactions.create(
                model=self.model, input=prompt, system_instruction=system, store=False,
                response_format={"type": "text", "mime_type": "application/json",
                                 "schema": schema.model_json_schema()},
                generation_config={"max_output_tokens": max_output_tokens, "thinking_level": "low"},
                timeout=timeout_s, automatic_continuation=False)
        except Exception as e:  # the SDK raises from several unrelated class hierarchies
            raise _translate(e, timed_out=time.monotonic() >= deadline) from e
        finally:
            _call.deadline = None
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


def _translate(e: Exception, timed_out: bool = False) -> LLMError:
    code = getattr(e, "status_code", None) or getattr(e, "code", None)
    if isinstance(code, int):
        return LLMError({401: "auth", 403: "auth", 404: "model_not_found", 429: "rate_limited"}
                        .get(code, f"http_{code}"), retryable=code >= 500)
    timed_out = timed_out or "timeout" in type(e).__name__.lower()
    return LLMError("timeout" if timed_out else "connection", retryable=True)


class _DeadlineTransport(httpx.BaseTransport):
    """Ends each request at the deadline of the generate() call that sent it.

    httpx timeouts apply to each phase and each socket read, so a slow or trickling response could run
    far past them. Here every phase is capped at the time left, and a timer shuts the socket down when
    the deadline passes, which wakes a blocked read at once: the request stops, the server sees the
    connection close and the worker thread is freed. Connections are not kept alive, so every request
    opens its own socket and the timer knows which one to shut.
    """

    def __init__(self) -> None:
        self._inner = httpx.HTTPTransport(limits=httpx.Limits(max_keepalive_connections=0))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        deadline = getattr(_call, "deadline", None)
        if deadline is None:
            return self._inner.handle_request(request)
        left = deadline - time.monotonic()
        if left <= 0:
            raise httpx.PoolTimeout("call deadline passed", request=request)
        watchdog = _Watchdog(left, request.extensions.get("trace"))
        request.extensions = {**request.extensions, "trace": watchdog.trace,
                              "timeout": dict.fromkeys(("connect", "read", "write", "pool"), left)}
        try:
            response = self._inner.handle_request(request)
        except BaseException:
            watchdog.stop()
            raise
        return httpx.Response(response.status_code, headers=response.headers,
                              stream=_WatchedStream(response.stream, watchdog),
                              extensions=response.extensions)

    def close(self) -> None:
        self._inner.close()


class _Watchdog:
    def __init__(self, seconds: float, chained: Callable | None):
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None
        self._expired = False
        self._chained = chained
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def trace(self, name: str, info: dict) -> None:
        # The stream after TLS replaces the plain one, so the last of these is the socket in use.
        if name.endswith(("connect_tcp.complete", "start_tls.complete")):
            sock = info["return_value"].get_extra_info("socket")
            with self._lock:
                self._socket, expired = sock, self._expired
            if expired:
                _shutdown(sock)
        if self._chained:
            self._chained(name, info)

    def _expire(self) -> None:
        with self._lock:
            self._expired, sock = True, self._socket
        if sock is not None:
            _shutdown(sock)

    def stop(self) -> None:
        self._timer.cancel()


def _shutdown(sock: socket.socket) -> None:
    # The C-level method, not SSLSocket.shutdown, which would drop the TLS object under the reading thread.
    try:
        _socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:
        pass  # already closed


class _WatchedStream(httpx.SyncByteStream):
    def __init__(self, inner: httpx.SyncByteStream, watchdog: _Watchdog):
        self._inner, self._watchdog = inner, watchdog

    def __iter__(self) -> Iterator[bytes]:
        yield from self._inner

    def close(self) -> None:
        self._watchdog.stop()
        self._inner.close()
