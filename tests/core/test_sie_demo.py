from contextlib import contextmanager
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
import traceback
from urllib.error import URLError

import pytest

from agentkit.sie import HttpSIE, SIEError, StubSIE, from_env
from agentkit.trace import Candidate


@contextmanager
def fake_server(responses):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, dict(self.headers), body))
            response = responses[min(len(calls) - 1, len(responses) - 1)]
            status, headers, body = response
            payload = json.dumps(body).encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_http_all_protocol_methods(monkeypatch):
    monkeypatch.setenv("SIE_API_KEY", "test-only-fake_credential")
    entities = [{"text": "Ada", "label": "person", "start": 0, "end": 3, "score": 0.99}]
    replies = [
        {"items": [{"dense": {"dims": 2, "dtype": "float32", "values": [1, 0]}},
                   {"dense": {"dims": 2, "dtype": "float32", "values": [0, 1]}}]},
        {"scores": [{"item_id": "1", "rank": 0, "score": 0.9},
                    {"item_id": "0", "rank": 1, "score": 0.2}]},
        {"items": [{"entities": entities}]},
        {"items": [{"classifications": [{"label": "no", "score": 0.1}, {"label": "yes", "score": 0.9}]}]},
        {"choices": [{"message": {"role": "assistant", "content": "Hello"}}]},
    ]
    with fake_server([(200, {}, body) for body in replies]) as (url, calls):
        client = HttpSIE(url)
        assert client.encode(["one", "two"], "org/encoder") == [[1.0, 0.0], [0.0, 1.0]]
        assert client.last_latency_ms > 0
        assert client.score("query", ["one", "two"], "org/reranker") == [0.2, 0.9]
        assert client.extract("Ada", ["person"], "org/ner") == entities
        assert client.classify("hello", ["yes", "no"], "org/classifier") == [Candidate("yes", 0.9), Candidate("no", 0.1)]
        assert client.generate([{"role": "user", "content": "hi"}], "org/chat", 12) == "Hello"
        assert [call[0] for call in calls] == ["/v1/encode/org/encoder", "/v1/score/org/reranker",
                                             "/v1/extract/org/ner", "/v1/extract/org/classifier",
                                             "/v1/chat/completions"]
        assert [call[2] for call in calls] == [
            {"items": [{"text": "one"}, {"text": "two"}], "params": {"output_types": ["dense"]}},
            {"query": {"text": "query"}, "items": [{"id": "0", "text": "one"}, {"id": "1", "text": "two"}]},
            {"items": [{"text": "Ada"}], "params": {"labels": ["person"]}},
            {"items": [{"text": "hello"}], "params": {"labels": ["yes", "no"]}},
            {"model": "org/chat", "messages": [{"role": "user", "content": "hi"}], "max_completion_tokens": 12},
        ]
        for _, headers, _ in calls:
            assert headers["Authorization"] == "Bearer test-only-fake_credential"
            assert headers["Accept"] == headers["Content-Type"] == "application/json"
        assert "test-only-fake_credential" not in repr(vars(client))


@pytest.mark.parametrize("status", [400, 401, 429, 500, 503])
def test_http_errors_redact_credentials_and_bound_retries(monkeypatch, status):
    fake_credential = "test-credential-never-in-error"
    monkeypatch.setenv("SIE_API_KEY", fake_credential)
    waits = []
    monkeypatch.setattr("agentkit.sie.time.sleep", waits.append)
    with fake_server([(status, {"Retry-After": "2"}, {"error": f"Authorization: Bearer {fake_credential}"})]) as (url, calls):
        client = HttpSIE(url)
        with pytest.raises(SIEError) as caught:
            client.encode(["x"], "m")
        formatted = "".join(traceback.format_exception(caught.value))
        assert fake_credential not in str(caught.value) and fake_credential not in formatted
        assert "[REDACTED]" in str(caught.value)
        assert len(calls) == (4 if status == 429 else 1)
        assert waits == ([2.0] * 3 if status == 429 else [])
        assert client.last_latency_ms > 0


def test_retry_after_seconds_and_date(monkeypatch):
    waits = []
    monkeypatch.setattr("agentkit.sie.time.sleep", waits.append)
    monkeypatch.setattr("agentkit.sie.time.time", lambda: 1000)
    with fake_server([
        (429, {"Retry-After": "3"}, {}),
        (429, {"Retry-After": formatdate(1005, usegmt=True)}, {}),
        (200, {}, {"items": [{"dense": {"values": [0.5]}}]}),
    ]) as (url, calls):
        assert HttpSIE(url).encode(["x"], "m") == [[0.5]]
        assert waits == [3.0, 5.0]
        assert len(calls) == 3
        assert calls[0][2] == calls[1][2] == calls[2][2]


def test_transport_error_redaction(monkeypatch):
    fake_credential = "transport-fake_credential"
    monkeypatch.setenv("SIE_API_KEY", fake_credential)
    client = HttpSIE("http://127.0.0.1:1")

    def fail(*args, **kwargs):
        raise URLError(f"Authorization: Bearer {fake_credential}")

    monkeypatch.setattr(client._opener, "open", fail)
    with pytest.raises(SIEError) as caught:
        client.score("q", ["d"], "m")
    assert fake_credential not in "".join(traceback.format_exception(caught.value))


def test_redirect_does_not_forward_credentials(monkeypatch):
    monkeypatch.setenv("SIE_API_KEY", "redirect-fake_credential")
    with fake_server([(200, {}, {})]) as (other_url, other_calls):
        with fake_server([(307, {"Location": other_url}, {})]) as (url, calls):
            with pytest.raises(SIEError, match="307"):
                HttpSIE(url).encode(["x"], "m")
            assert len(calls) == 1 and not other_calls


@pytest.mark.parametrize("method,body", [
    ("encode", {"items": [{"dense": {"values": ["malformed-fake_credential"]}}]}),
    ("score", {"scores": [{"item_id": "0", "score": "malformed-fake_credential"}]}),
    ("extract", {"items": [{"error": {"message": "malformed-fake_credential"}}]}),
    ("classify", {"items": [{"classifications": [{"label": "a", "score": "malformed-fake_credential"}]}]}),
    ("generate", {"choices": []}),
])
def test_malformed_responses_are_sanitized(monkeypatch, method, body):
    monkeypatch.setenv("SIE_API_KEY", "malformed-fake_credential")
    args = {"encode": (["x"], "m"), "score": ("q", ["x"], "m"),
            "extract": ("x", ["a"], "m"), "classify": ("x", ["a"], "m"),
            "generate": ([{"role": "user", "content": "x"}], "m")}
    with fake_server([(200, {}, body)]) as (url, _):
        with pytest.raises(SIEError) as caught:
            getattr(HttpSIE(url), method)(*args[method])
        assert "malformed-fake_credential" not in "".join(traceback.format_exception(caught.value))


def test_from_env_and_credential_read_per_call(monkeypatch):
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    monkeypatch.delenv("SIE_BASE_URL", raising=False)
    assert isinstance(from_env(), StubSIE)
    monkeypatch.setenv("SIE_API_KEY", "serverless-fake_credential")
    assert from_env().base_url == "https://api.superlinked.com"
    with fake_server([(200, {}, {"items": [{"dense": {"values": [1]}}]})]) as (url, calls):
        monkeypatch.setenv("SIE_BASE_URL", url)
        client = from_env()
        assert client.base_url == url
        monkeypatch.setenv("SIE_API_KEY", "rotated-fake_credential")
        client.encode(["x"], "m")
        assert calls[-1][1]["Authorization"] == "Bearer rotated-fake_credential"
        monkeypatch.delenv("SIE_API_KEY")
        client.encode(["x"], "m")
        assert "Authorization" not in calls[-1][1]


def test_stub_every_method_is_deterministic_and_process_stable():
    def outputs(client):
        return [client.encode(["hello", "world"], "m"), client.score("query", ["a", "b"], "m"),
                client.extract("Ada reads books", ["person", "thing"], "m"),
                [(c.label, c.score) for c in client.classify("hello", ["a", "b"], "m")],
                client.generate([{"role": "user", "content": "hi"}], "m")]

    first = outputs(StubSIE(7))
    assert first == outputs(StubSIE(7))
    assert first != outputs(StubSIE(8))
    assert StubSIE().classify("x", [], "m") == []
    assert StubSIE().extract("", ["a"], "m") == []
    script = ("from agentkit.sie import StubSIE; "
              "print(StubSIE(7).classify('hello', ['a','b'], 'm'))")
    outputs_by_process = [subprocess.check_output([sys.executable, "-c", script], text=True,
                          env={**os.environ, "PYTHONHASHSEED": seed}) for seed in ("11", "22")]
    assert outputs_by_process[0] == outputs_by_process[1]


def test_demo_twenty_items_and_reproducible_output():
    root = Path(__file__).resolve().parents[2]
    command = [sys.executable, str(root / "examples" / "core_demo.py"), "--seed", "7"]
    first = subprocess.check_output(command, text=True)
    assert first == subprocess.check_output(command, text=True)
    assert first.count("| ticket-") == 60
    assert "Per-variant totals" in first
    assert "| large model only | 20 |" in first
    assert "| 0.400000 | 2000.000 | 20 |" in first
