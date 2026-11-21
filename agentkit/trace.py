"""Append-only decision trace.

One TraceEvent per decision: a rule firing, a small-model call, a large-model call,
a tool call, a guard check, or a human approval. Traces are what the demo screen
and the comparison table are built from, so every field must be filled honestly
(cost 0.0 means "measured as free", not "unknown"; use extra["cost_unknown"]=True).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Literal, Protocol, Sequence

Kind = Literal["rule", "small_model", "large_model", "tool_call", "guard", "human"]


@dataclass(frozen=True)
class Candidate:
    label: str
    score: float


@dataclass(frozen=True)
class TraceEvent:
    run_id: str
    step: int
    kind: Kind
    task: str                      # e.g. "classify_dispute", "extract_invoice_fields"
    model: str | None = None       # model identifier; None for rules and humans
    candidates: tuple[Candidate, ...] = ()
    chosen: str | None = None
    confidence: float | None = None
    escalated: bool = False        # True when this tier handed the item to the next tier
    reason: str = ""               # why this tier decided, or why it escalated
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    evidence_ids: tuple[str, ...] = ()
    scenario_fingerprint: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class TraceSink(Protocol):
    def emit(self, event: TraceEvent) -> None: ...

    def events(self, run_id: str | None = None) -> Sequence[TraceEvent]: ...


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    steps: int
    escalations: int
    large_model_calls: int
    total_cost_usd: float
    total_latency_ms: float


def json_value(value: Any) -> Any:
    """Convert records and read-only JSON containers without deepcopy."""
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: json_value(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_value(item) for item in value]
    return value


class MemoryTraceSink:
    def __init__(self) -> None:
        self._events: list[TraceEvent] = []

    def emit(self, event: TraceEvent) -> None:
        self._events.append(event)

    def events(self, run_id: str | None = None) -> Sequence[TraceEvent]:
        return tuple(e for e in self._events if run_id is None or e.run_id == run_id)


class JsonlTraceSink:
    """Append on every emit, closing the file before returning."""

    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def emit(self, event: TraceEvent) -> None:
        line = json.dumps(json_value(event), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    def events(self, run_id: str | None = None) -> Sequence[TraceEvent]:
        if not self.path.exists():
            return ()
        return tuple(e for e in load_jsonl(self.path) if run_id is None or e.run_id == run_id)


def load_jsonl(path: str) -> list[TraceEvent]:
    result = []
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            data = json.loads(line)
            data["candidates"] = tuple(Candidate(**c) for c in data.get("candidates", ()))
            data["evidence_ids"] = tuple(data.get("evidence_ids", ()))
            result.append(TraceEvent(**data))
    return result


def summarize(events: Sequence[TraceEvent]) -> RunSummary:
    """Summarize one run; an empty run has the empty string as its ID."""
    ids = {event.run_id for event in events}
    if len(ids) > 1:
        raise ValueError("summarize requires events from a single run")
    return RunSummary(
        run_id=next(iter(ids), ""), steps=len(events),
        escalations=sum(e.escalated for e in events),
        large_model_calls=sum(e.kind == "large_model" for e in events),
        total_cost_usd=sum((e.cost_usd for e in events), 0.0),
        total_latency_ms=sum((e.latency_ms for e in events), 0.0),
    )
