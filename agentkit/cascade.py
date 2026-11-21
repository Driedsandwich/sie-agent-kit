"""Small model first, escalate only when a measured rule says so.

Tiers are tried in order (e.g. rules -> small SIE model -> large LLM). A tier's
answer is accepted when its confidence clears the policy; otherwise the item goes
to the next tier and the reason is written to the trace.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from .trace import Candidate, Kind, TraceEvent, TraceSink


@dataclass(frozen=True)
class TierResult:
    label: str | None
    confidence: float
    candidates: tuple[Candidate, ...] = ()
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    evidence_ids: tuple[str, ...] = ()
    model: str | None = None


class Tier(Protocol):
    name: str
    kind: Kind

    def decide(self, task: str, payload: Mapping[str, Any]) -> TierResult: ...


@dataclass(frozen=True)
class EscalationPolicy:
    min_confidence: float = 0.8
    min_margin: float = 0.0                 # top1 - top2 score gap required to accept
    escalate_on_disagreement: bool = False  # compare two cheap tiers before accepting
    max_cost_usd_per_item: float | None = None


@dataclass(frozen=True)
class Decision:
    label: str | None
    decided_by: str
    escalations: int
    total_cost_usd: float
    total_latency_ms: float
    events: tuple[TraceEvent, ...]


def run_cascade(
    task: str,
    payload: Mapping[str, Any],
    tiers: Sequence[Tier],
    policy: EscalationPolicy,
    sink: TraceSink,
    run_id: str,
    step: int,
) -> Decision:
    raise NotImplementedError
