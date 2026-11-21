from http.client import HTTPConnection
import json
import threading

import pytest

from agentkit.surface.rest import create_server


@pytest.fixture
def http(notes):
    registry, service = notes
    server = create_server(registry, port=0)
    assert server.server_address[0] == "127.0.0.1"
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    def request(method, path, args=None, *, body=None):
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            if args is not None:
                body = json.dumps(args)
            connection.request(method, path, body=body, headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            assert response.getheader("Content-Type").startswith("application/json")
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    try:
        yield request, registry, service
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_rest_endpoints_and_conflict(http):
    request, registry, service = http
    status, specs = request("GET", "/tools")
    assert status == 200 and [s["name"] for s in specs] == ["get_note", "set_note"]
    args = {"id": "a", "text": "hello"}
    status, preview = request("POST", "/tools/set_note?dry_run=1&run_id=rest", args)
    assert status == 200 and service.records == {}
    args["preconditions"] = preview["preconditions"]
    assert request("POST", "/tools/set_note?run_id=rest", args)[0] == 200
    assert request("POST", "/tools/set_note?run_id=rest", args)[0] == 409
    assert request("POST", "/tools/get_note", {"id": "a"}) == (200, {"text": "hello", "version": 1})
    status, events = request("GET", "/trace?run_id=rest")
    assert status == 200 and len(events) == 3
    assert [e["extra"]["dry_run"] for e in events] == [True, False, False]
    assert request("GET", "/trace?run_id=missing") == (200, [])
    assert len(request("GET", "/trace")[1]) == 4


@pytest.mark.parametrize("path,body,status", [
    ("/tools/get_note", "{}", 400), ("/tools/get_note", "[]", 400),
    ("/tools/get_note", '{"id":1}', 400), ("/tools/get_note", '{"id":"a","extra":1}', 400),
    ("/tools/get_note", "{", 400), ("/tools/get_note", '{"id":NaN}', 400),
    ("/tools/set_note?dry_run=banana", "{}", 400),
    ("/tools/set_note", '{"id":"a","text":"x","dry_run":"yes"}', 400),
    ("/tools/unknown", "{}", 404), ("/other", "{}", 404),
])
def test_rest_errors(http, path, body, status):
    request, _, service = http
    code, result = request("POST", path, body=body)
    assert code == status and "error" in result
    assert service.records == {}


def test_query_preview_overrides_body_false_and_unknown_get(http):
    request, _, service = http
    assert request("POST", "/tools/set_note?dry_run=1", {
        "id": "a", "text": "x", "dry_run": False,
    })[0] == 200
    assert service.records == {}
    assert request("GET", "/unknown")[0] == 404


def test_rest_redacts_failed_arguments(http):
    request, _, _ = http
    assert request("POST", "/tools/get_note?run_id=secret", {"id": "a", "api_key": "sensitive"})[0] == 400
    trace = request("GET", "/trace?run_id=secret")[1]
    assert trace[0]["extra"]["arguments"]["api_key"] == "[redacted]"
    assert "sensitive" not in json.dumps(trace)
