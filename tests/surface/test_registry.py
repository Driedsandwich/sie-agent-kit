from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from agentkit.surface import ToolSpec
from agentkit.surface.registry import (
    PreconditionError, ToolExecutionError, ToolRegistry, UnknownToolError, ValidationError,
)
from agentkit.trace import JsonlTraceSink, TraceEvent, json_value, summarize


@pytest.mark.parametrize("schema,value", [
    ({"type": "integer"}, True), ({"type": "integer"}, 1.5),
    ({"type": "number"}, "1"), ({"type": "number"}, False),
    ({"type": "string"}, 3), ({"type": "boolean"}, 1),
    ({"type": "null"}, "null"), ({"type": "array"}, {}),
    ({"type": "object"}, []), ({"enum": [1]}, True),
    ({"enum": [{"x": True}]}, {"x": 1}),
    ({"type": "integer", "minimum": 1}, 0),
    ({"type": "number", "maximum": 3}, 4),
    ({"min": 0, "max": 2}, -1), ({"min": 0, "max": 2}, 3),
    ({"exclusiveMinimum": 0}, 0), ({"exclusiveMaximum": 3}, 3),
    ({"type": "string", "minLength": 2}, "a"),
    ({"type": "string", "maxLength": 2}, "abc"),
    ({"type": "array", "minItems": 1}, []),
    ({"type": "array", "maxItems": 1}, [1, 2]),
    ({"type": "array", "items": {"type": "integer"}}, [1, "x"]),
    ({"type": "object", "required": ["nested"]}, {}),
    ({"type": "object", "additionalProperties": False}, {"extra": 1}),
    ({"type": "number"}, float("nan")), ({"type": "number"}, float("inf")),
])
def test_validation_rejects_before_invoking(schema, value):
    registry = ToolRegistry()
    calls = []
    registry.register(ToolSpec("check", "check", {
        "type": "object", "properties": {"value": schema}, "required": ["value"],
    }, False), lambda value: calls.append(value))
    with pytest.raises(ValidationError):
        registry.call("check", {"value": value})
    assert calls == []
    assert len(registry.events()) == 1
    assert registry.events()[0].reason == "ValidationError"


@pytest.mark.parametrize("schema,value", [
    ({"type": "integer"}, 2.0), ({"type": ["null", "string"]}, None),
    ({"minimum": 1, "maximum": 2}, 2), ({"enum": [1]}, 1.0),
    ({"type": "object", "additionalProperties": {"type": "integer"}}, {"x": 1}),
])
def test_valid_values_are_not_coerced(schema, value):
    registry = ToolRegistry()
    registry.register(ToolSpec("echo", "echo", {
        "type": "object", "properties": {"value": schema}, "required": ["value"],
    }, False), lambda value: value)
    assert registry.call("echo", {"value": value}) == value


def test_dry_run_real_call_and_stale_replay(notes):
    registry, service = notes
    args = {"id": "a", "text": "new"}
    before = service.snapshot()
    preview = registry.call("set_note", args, dry_run=True)
    assert service.snapshot() == before
    assert preview["diff"][0]["before"] is None
    assert preview["diff"][0]["after"] == {"text": "new", "version": 1}
    assert preview["preconditions"] == [{"record_id": "notes/a", "version": 0}]
    commit = {**args, "preconditions": preview["preconditions"]}
    assert registry.call("set_note", commit)["version"] == 1
    assert registry.call("get_note", {"id": "a"}) == {"text": "new", "version": 1}
    after = service.snapshot()
    with pytest.raises(PreconditionError, match="Stale preconditions.*notes/a"):
        registry.call("set_note", commit)
    assert service.snapshot() == after
    assert args == {"id": "a", "text": "new"}


def test_outside_change_is_detected(notes):
    registry, service = notes
    args = {"id": "a", "text": "preview"}
    preview = registry.call("set_note", args, dry_run=True)
    service.request("set_note", {"id": "a", "text": "intervening"})
    with pytest.raises(PreconditionError):
        registry.call("set_note", {**args, "preconditions": preview["preconditions"]})
    assert service.records["a"]["text"] == "intervening"


@pytest.mark.parametrize("preconditions", [None, {}, [], [{"record_id": "notes/a", "version": True}],
    [{"record_id": "notes/a", "version": -1}], [{"record_id": "notes/a"}],
    [{"record_id": "notes/a", "version": 0}] * 2,
    [{"record_id": "notes/other", "version": 0}],
])
def test_malformed_or_incomplete_preconditions_refuse_write(notes, preconditions):
    registry, service = notes
    before = service.snapshot()
    with pytest.raises((ValidationError, PreconditionError)):
        registry.call("set_note", {"id": "a", "text": "x", "preconditions": preconditions})
    assert service.snapshot() == before


def test_dependency_changes_and_missing_records():
    registry = ToolRegistry()
    versions = {"a": 1, "b": 1}
    commits = []

    def write(*, dry_run):
        if dry_run:
            return {"diff": {"a": "new"}, "preconditions": [
                {"record_id": key, "version": version} for key, version in versions.items()]}
        commits.append(True)

    registry.register(ToolSpec("write", "write", {"type": "object"}, True), write)
    preview = registry.call("write", {}, dry_run=True)
    versions["b"] += 1
    with pytest.raises(PreconditionError):
        registry.call("write", {"preconditions": preview["preconditions"]})
    del versions["b"]
    with pytest.raises(PreconditionError):
        registry.call("write", {"preconditions": preview["preconditions"]})
    assert not commits


def test_concurrent_commits_have_one_winner(notes):
    registry, service = notes
    args = {"id": "a", "text": "x"}
    preview = registry.call("set_note", args, dry_run=True)

    def commit(_):
        try:
            registry.call("set_note", {**args, "preconditions": preview["preconditions"]})
            return True
        except PreconditionError:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(commit, range(8))) == 1
    assert service.records["a"]["version"] == 1
    assert [e.step for e in registry.events()] == list(range(9))


def test_reads_ignore_dry_run_and_preview_flag_cannot_be_disabled(notes):
    registry, service = notes
    assert registry.call("get_note", {"id": "a"}, dry_run=True) is None
    assert registry.events()[-1].extra["dry_run"] is False
    registry.call("set_note", {"id": "a", "text": "x", "dry_run": False}, dry_run=True)
    assert service.records == {}


def test_traces_redact_nested_credentials_and_keep_caller_arguments(tmp_path):
    sink = JsonlTraceSink(str(tmp_path / "trace.jsonl"))
    registry = ToolRegistry()
    registry.register(ToolSpec("echo", "echo", {"type": "object"}, False), lambda **args: args)
    args = {"apiKey": "sensitive-one", "nested": [{"Authorization": "sensitive-two",
            "private_key": "sensitive-three", "refreshToken": "sensitive-four"}], "safe": "visible"}
    assert registry.call("echo", args, sink=sink, run_id="r") == args
    event = sink.events("r")[0]
    serialized = json.dumps(json_value(event))
    assert "sensitive" not in serialized
    assert event.extra["arguments"]["safe"] == "visible"
    assert serialized.count("[redacted]") == 4
    assert event.kind == "tool_call" and event.extra["tool"] == "echo"
    assert event.latency_ms >= 0
    assert summarize(sink.events("r")).steps == 1
    assert registry.events() == ()


def test_failure_traces_do_not_echo_tool_errors():
    registry = ToolRegistry()

    def fail(api_key):
        raise RuntimeError(api_key)

    registry.register(ToolSpec("fail", "fail", {"type": "object"}, False), fail)
    with pytest.raises(ToolExecutionError) as error:
        registry.call("fail", {"api_key": "sensitive"})
    assert "sensitive" not in str(error.value)
    assert "sensitive" not in json.dumps(json_value(registry.events()))
    with pytest.raises(UnknownToolError):
        registry.call("missing", {})
    assert len(registry.events()) == 2


def test_specs_are_detached_and_duplicate_registration_rejected(notes):
    registry, _ = notes
    spec = registry.list_specs()[1]
    assert spec.input_schema["properties"]["dry_run"]["type"] == "boolean"
    spec.input_schema["properties"].clear()
    assert "text" in registry.list_specs()[1].input_schema["properties"]
    with pytest.raises(ValueError, match="already registered"):
        registry.register(ToolSpec("get_note", "duplicate", {"type": "object"}, False), lambda: None)


def test_write_contract_is_checked():
    registry = ToolRegistry()
    spec = ToolSpec("write", "write", {"type": "object"}, True)
    with pytest.raises(TypeError, match="dry_run"):
        registry.register(spec, lambda: None)
    registry.register(spec, lambda *, dry_run: {})
    with pytest.raises(ToolExecutionError, match="diff and preconditions"):
        registry.call("write", {}, dry_run=True)


def test_unknown_schema_constraint_fails_at_registration():
    with pytest.raises(ValueError, match="unsupported schema keyword"):
        ToolRegistry().register(ToolSpec("x", "x", {
            "type": "object", "properties": {"x": {"pattern": "a+"}},
        }, False), lambda x: x)


def test_steps_continue_existing_run_and_errors_are_traced(notes):
    registry, _ = notes
    registry.sink.emit(TraceEvent("r", 7, "rule", "earlier"))
    with pytest.raises(ValidationError, match="required"):
        registry.call("get_note", {}, run_id="r")
    assert registry.events("r")[-1].step == 8
    with pytest.raises(ValidationError, match="expected object"):
        registry.call("get_note", [], run_id="other")
    assert registry.events("other")[0].step == 0
