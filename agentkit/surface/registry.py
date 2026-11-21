"""Shared invocation, optimistic preconditions, and trace recording.

Tools are synchronous callables invoked as fn(**arguments). Write tools also
accept dry_run: bool. Their pure preview returns {"diff": ..., "preconditions":
[{"record_id": "service/id", "version": 1}, ...]}. Version 0 means absent.
Every dependency must be listed, including records consulted but not written.
Pass the returned preconditions as an argument on a subsequent real call.

The registry re-plans and compares the complete dependency set under one lock.
All access to a shared service must use this registry (or the same external
transaction lock); arbitrary outside writers require backend compare-and-swap.
Purity and completeness of previews are the tool author's responsibility.
"""
from __future__ import annotations

from copy import deepcopy
import inspect
import re
import threading
import time
from typing import Any

from . import ToolSpec
from .validation import ValidationError, check_json, check_schema, validate
from ..trace import MemoryTraceSink, TraceEvent, json_value


class UnknownToolError(ValueError):
    pass


class PreconditionError(ValueError):
    """The records a preview relied on have changed."""


class ToolExecutionError(RuntimeError):
    """A sanitized failure from a tool implementation."""


PRECONDITIONS_SCHEMA = {
    "type": "array", "items": {
        "type": "object", "required": ["record_id", "version"],
        "properties": {"record_id": {"type": "string", "minLength": 1},
                       "version": {"type": "integer", "minimum": 0}},
        "additionalProperties": False,
    },
}


def redact(value: Any) -> Any:
    """Redact credential-like keys recursively, without changing the input."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            sensitive = any(word in normalized for word in (
                "password", "passwd", "secret", "token", "apikey", "authorization",
                "credential", "privatekey", "accesskey", "sessionkey", "cookie",
            )) or normalized in {"key", "auth", "pwd"}
            result[str(key)] = "[redacted]" if sensitive else redact(item)
        return result
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        import math
        return value if math.isfinite(value) else "[non-finite number]"
    return "[non-JSON value]"


def _versions(preconditions):
    validate(preconditions, PRECONDITIONS_SCHEMA, "preconditions")
    versions = {p["record_id"]: p["version"] for p in preconditions}
    if len(versions) != len(preconditions):
        raise ValidationError("preconditions: duplicate record_id")
    return versions


class ToolRegistry:
    def __init__(self, *, sink=None):
        self.sink = sink if sink is not None else MemoryTraceSink()
        self._tools = {}
        self._lock = threading.RLock()

    def register(self, spec: ToolSpec, fn) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", spec.name):
            raise ValueError("tool name must contain only letters, digits, _, ., or -")
        if not callable(fn) or inspect.iscoroutinefunction(fn):
            raise TypeError("tools must be synchronous callables")
        schema = deepcopy(json_value(spec.input_schema))
        check_json(schema, "schema")
        check_schema(schema)
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError("tool input_schema must have type object")
        if {"dry_run", "preconditions"} & (schema.get("properties", {}).keys() | set(schema.get("required", []))):
            raise ValueError("dry_run and preconditions are reserved surface arguments")
        if spec.writes:
            params = inspect.signature(fn).parameters
            parameter = params.get("dry_run")
            if parameter is None or parameter.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY
            ):
                raise TypeError("write tools must explicitly accept dry_run as a keyword")
        with self._lock:
            if spec.name in self._tools:
                raise ValueError(f"tool already registered: {spec.name}")
            self._tools[spec.name] = (ToolSpec(spec.name, spec.description, schema, spec.writes), fn)

    def list_specs(self) -> list[ToolSpec]:
        """Detached specs including the shared write control arguments."""
        with self._lock:
            result = []
            for spec, _ in self._tools.values():
                schema = deepcopy(spec.input_schema)
                if spec.writes:
                    schema.setdefault("properties", {}).update({
                        "dry_run": {"type": "boolean", "default": False,
                                    "description": "Preview changes without changing service state."},
                        "preconditions": deepcopy(PRECONDITIONS_SCHEMA),
                    })
                result.append(ToolSpec(spec.name, spec.description, schema, spec.writes))
            return result

    def events(self, run_id=None):
        with self._lock:
            return deepcopy(tuple(self.sink.events(run_id)))

    @staticmethod
    def _invoke(fn, args, **controls):
        try:
            result = json_value(fn(**deepcopy(args), **controls))
            check_json(result, "result")
            return result
        except Exception as exc:
            # Tool errors can echo credentials. Keep arbitrary messages out of
            # transport responses and traces; developers can debug locally.
            raise ToolExecutionError(f"Tool execution failed ({type(exc).__name__})") from None

    def call(self, name, args, *, dry_run=False, sink=None, run_id=None):
        target = sink if sink is not None else self.sink
        run_id = run_id if run_id is not None else "surface"
        started = time.perf_counter()
        arguments = redact(args)
        reason = "completed"
        effective_dry_run = bool(dry_run)
        with self._lock:
            try:
                if name not in self._tools:
                    raise UnknownToolError(f"Unknown tool: {name}")
                spec, fn = self._tools[name]
                check_json(args)
                if not isinstance(args, dict):
                    raise ValidationError("arguments: expected object")
                payload = deepcopy(args)
                requested = payload.pop("dry_run", False)
                effective_dry_run = bool(requested or dry_run) if spec.writes else False
                if spec.writes and (type(requested) is not bool or type(dry_run) is not bool):
                    raise ValidationError("dry_run: expected boolean")
                supplied = "preconditions" in payload
                expected = payload.pop("preconditions", None) if spec.writes else None
                validate(payload, spec.input_schema)
                if not spec.writes:
                    return self._invoke(fn, payload)
                expected_versions = _versions(expected) if supplied else None
                try:
                    preview = self._invoke(fn, payload, dry_run=True)
                except ToolExecutionError:
                    if supplied:
                        raise PreconditionError("Cannot revalidate preconditions; preview is no longer valid") from None
                    raise
                if not isinstance(preview, dict) or not {"diff", "preconditions"} <= preview.keys():
                    raise ToolExecutionError("Write preview must return diff and preconditions")
                if not isinstance(preview["diff"], (dict, list)):
                    raise ToolExecutionError("Write preview diff must be an object or array")
                current_versions = _versions(preview["preconditions"])
                if preview["diff"] and not current_versions:
                    raise ToolExecutionError("Write preview must identify the records it relies on")
                if supplied and current_versions != expected_versions:
                    changed = sorted(key for key in current_versions.keys() | expected_versions.keys()
                                     if current_versions.get(key) != expected_versions.get(key))
                    raise PreconditionError("Stale preconditions; records changed: " + ", ".join(changed))
                if effective_dry_run:
                    return preview
                return self._invoke(fn, payload, dry_run=False)
            except Exception as exc:
                reason = type(exc).__name__
                raise
            finally:
                step = max((e.step for e in target.events(run_id)), default=-1) + 1
                target.emit(TraceEvent(
                    run_id=run_id, step=step, kind="tool_call", task=str(name),
                    reason=reason, latency_ms=(time.perf_counter() - started) * 1000,
                    extra={"tool": name, "dry_run": effective_dry_run,
                           "arguments": arguments, "cost_unknown": True},
                ))
