"""Append-only decision trace.

One TraceEvent per decision: a rule firing, a small-model call, a large-model call,
a tool call, a guard check, or a human approval. Traces are what the demo screen
and the comparison table are built from, so every field must be filled honestly
(cost 0.0 means "measured as free", not "unknown"; use extra["cost_unknown"]=True).
"""
from __future__ import annotations

from dataclasses import dataclass, field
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


def summarize(events: Sequence[TraceEvent]) -> RunSummary:  # implemented in the core build
    raise NotImplementedError
