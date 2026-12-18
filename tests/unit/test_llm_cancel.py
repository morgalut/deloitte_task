"""A model call that runs past its limit is aborted on the wire, not left running in the background."""
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from airport_intel.application.ports import LLMError
from airport_intel.infrastructure.llm import gemini
from airport_intel.infrastructure.llm.gemini import GeminiProvider, build_client

LIMIT = 1.0


class Answer(BaseModel):
    text: str


class _Stub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, mode: str):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.mode = mode
        self.requests = 0
        self.disconnected = threading.Event()  # the client closed the connection
        self.release = threading.Event()  # test is over: stop waiting


class _Handler(BaseHTTPRequestHandler):
    server: _Stub

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.requests += 1
        self.rfile.read(int(self.headers.get("content-length", 0)))
        if self.server.mode == "silent":
            # Never answer; recv returns b"" once the client has closed its end.
            self.connection.settimeout(0.05)
            while not self.server.release.is_set():
                try:
                    if self.connection.recv(1) == b"":
                        break
                except TimeoutError:
                    continue
                except OSError:
                    break
        else:
            # Trickle a body slowly: every single read succeeds, so per-read timeouts never fire.
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", "100000")
            self.end_headers()
            try:
                while not self.server.release.is_set():
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
        if not self.server.release.is_set():
            self.server.disconnected.set()
        self.close_connection = True


@pytest.fixture(params=["silent", "trickle"])
def stub(request):
    server = _Stub(request.param)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield server
    server.release.set()
    server.shutdown()
    server.server_close()


def _provider(server: _Stub) -> GeminiProvider:
    key = SecretStr("test-key")
    return GeminiProvider(key, "stub-model",
                          client=build_client(key, base_url=f"http://127.0.0.1:{server.server_port}"))


def test_call_past_its_limit_stops_and_frees_its_thread(stub):
    provider = _provider(stub)
    outcome = {}

    def call():
        started = time.monotonic()
        try:
            provider.generate(system="s", prompt="p", schema=Answer, max_output_tokens=10, timeout_s=LIMIT)
        except LLMError as e:
            outcome["error"] = e
        outcome["seconds"] = time.monotonic() - started

    worker = threading.Thread(target=call)  # stands in for a BoundedLLM pool thread
    worker.start()
    worker.join(LIMIT + 1.5)
    assert not worker.is_alive(), "the request kept running past its limit"
    assert outcome["error"].reason == "timeout" and outcome["error"].retryable
    assert outcome["seconds"] < LIMIT + 0.5
    assert stub.requests == 1  # no retry inside the SDK
    assert stub.disconnected.wait(1), "the server never saw the connection close"
    time.sleep(0.05)
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer) and t.is_alive()]


def test_deadline_already_passed_sends_nothing(stub):
    provider = _provider(stub)
    with pytest.raises(LLMError) as e:
        provider.generate(system="s", prompt="p", schema=Answer, max_output_tokens=10, timeout_s=0)
    assert e.value.reason == "timeout"
    assert stub.requests == 0


def test_transport_passes_a_normal_response_through_and_stops_its_timer():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]

        def answer():
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\nok")

        threading.Thread(target=answer, daemon=True).start()
        gemini._call.deadline = time.monotonic() + 5
        try:
            with httpx.Client(transport=gemini._DeadlineTransport()) as client:
                assert client.get(f"http://127.0.0.1:{port}/").text == "ok"
        finally:
            gemini._call.deadline = None
    time.sleep(0.05)
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer) and t.is_alive()]
