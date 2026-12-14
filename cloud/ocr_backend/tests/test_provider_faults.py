"""Provider faults through the REAL OpenAI SDK and real HTTP: a local server stands in for
api.openai.com (OPENAI_BASE_URL), so timeouts, refused connections, server errors and malformed
bodies travel the same code path as in production. No request leaves this machine and nothing is
billed. These tests say nothing about recognition accuracy."""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from basira_cloud_ocr.app import create_app
from test_service import AUTH, post, settings


def response_body(output_text):
    return {
        "id": "resp_local", "object": "response", "created_at": 0, "status": "completed",
        "model": "gpt-6-luna", "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
        "output": [{"type": "message", "id": "msg_local", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": output_text, "annotations": []}]}],
        "usage": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110,
                  "input_tokens_details": {"cached_tokens": 0},
                  "output_tokens_details": {"reasoning_tokens": 0}},
    }


class FakeProvider(BaseHTTPRequestHandler):
    mode = "ok"
    seen = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        FakeProvider.seen.append((self.path, json.loads(self.rfile.read(length) or b"{}")))
        if self.mode == "hang":
            time.sleep(4)
            return
        if self.mode == "server_error":
            return self.send(500, {"error": {"message": "boom", "type": "server_error"}})
        if self.mode == "rate_limited":
            return self.send(429, {"error": {"message": "slow down", "type": "rate_limit"}})
        if self.mode == "bad_key":
            return self.send(401, {"error": {"message": "bad key", "type": "invalid_request_error"}})
        if self.mode == "not_json":
            return self.send(200, b"<html>proxy error</html>", "text/html")
        text = {"ok": json.dumps({"status": "completed", "lines": [{"text": "PLATFORM 3", "language": "en"}],
                                  "uncertain": False}),
                "malformed_output": "Sure! The sign says PLATFORM 3.",
                "wrong_shape": json.dumps({"status": "completed", "text": "PLATFORM 3"})}[self.mode]
        self.send(200, response_body(text))

    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def provider(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeProvider)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_address[1]}/v1")
    FakeProvider.mode, FakeProvider.seen = "ok", []
    yield FakeProvider
    server.shutdown()
    server.server_close()


def client(timeout_s=2.0):
    return TestClient(create_app(settings(timeout_s=timeout_s)))   # the real openai.OpenAI client


def error_code(reply):
    return reply.json()["error"]["code"]


def test_a_good_answer_travels_the_real_sdk(provider):
    reply = post(client(), language="en")
    assert reply.status_code == 200, reply.text
    assert reply.json()["text"] == "PLATFORM 3"
    path, request = provider.seen[0]
    assert path == "/v1/responses"
    assert request["store"] is False and request["model"] == "gpt-6-luna"
    assert [part["type"] for part in request["input"][0]["content"]] == \
        ["input_text", "input_image", "input_image", "input_image"]
    assert request["text"]["format"]["strict"] is True


def test_provider_timeout_is_504_and_not_retried(provider):
    provider.mode = "hang"
    started = time.monotonic()
    reply = post(client())
    assert (reply.status_code, error_code(reply)) == (504, "provider_timeout")
    assert time.monotonic() - started < 3.9, "the 2 s timeout must end the wait"
    assert len(provider.seen) == 1, "max_retries=0: one call only"


def test_unreachable_provider_is_503(monkeypatch):
    with socket.socket() as probe:               # a port that nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{port}/v1")
    # Windows answers a closed loopback port only after ~2 s of SYN retries: allow more than that.
    reply = post(client(timeout_s=10.0))
    assert (reply.status_code, error_code(reply)) == (503, "provider_unreachable")


@pytest.mark.parametrize("mode,status,code", [
    ("server_error", 502, "provider_error"),
    ("rate_limited", 503, "provider_busy"),
    ("bad_key", 502, "provider_auth"),
    ("not_json", 502, None),
    ("malformed_output", 502, "malformed_model_output"),
    ("wrong_shape", 502, "malformed_model_output"),
])
def test_provider_failures_never_reach_the_phone_as_text(provider, mode, status, code):
    provider.mode = mode
    reply = post(client())
    assert reply.status_code == status, reply.text
    body = reply.json()
    assert "text" not in body and "lines" not in body
    if code:
        assert error_code(reply) == code
    assert "boom" not in reply.text and "bad key" not in reply.text, "provider messages stay on the server"


def test_auth_is_checked_before_anything_is_sent(provider):
    reply = post(client(), headers={"Authorization": "Bearer wrong-token-0000000000"})
    assert reply.status_code == 401
    assert provider.seen == []
