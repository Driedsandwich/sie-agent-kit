"""Small model first, escalate only when a measured rule says so.

Tiers are tried in order (e.g. rules -> small SIE model -> large LLM). A tier's
answer is accepted when its confidence clears the policy; otherwise the item goes
to the next tier and the reason is written to the trace.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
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
    """Apply measured gates after each call (cost is only known on return).

    Confirmation is a real second call and its cost counts toward acceptance of
    the first answer. On disagreement skip the second answer too, unless it is
    the last-tier fallback. Missing candidate margins are treated as zero;
    a single candidate is compared with a zero-scored runner-up.
    """
    if not tiers:
        raise ValueError("run_cascade requires at least one tier")
    events: list[TraceEvent] = []
    total_cost = total_latency = 0.0
    first: TierResult | None = None

    def failures(result: TierResult) -> list[str]:
        reasons = []
        if result.label is None:
            reasons.append("missing label")
        if not math.isfinite(result.confidence) or result.confidence < policy.min_confidence:
            reasons.append(f"confidence {result.confidence:.2f} < {policy.min_confidence:.2f}")
        scores = sorted((c.score for c in result.candidates), reverse=True)
        margin = scores[0] - (scores[1] if len(scores) > 1 else 0.0) if scores else 0.0
        if not all(math.isfinite(s) for s in scores) or margin < policy.min_margin:
            reasons.append(f"margin {margin:.2f} < {policy.min_margin:.2f}")
        if policy.max_cost_usd_per_item is not None and total_cost > policy.max_cost_usd_per_item:
            reasons.append(f"cost {total_cost:.6f} > max_cost_usd_per_item {policy.max_cost_usd_per_item:.6f}")
        return reasons

    for index, tier in enumerate(tiers):
        result = tier.decide(task, payload)
        if any(not math.isfinite(v) or v < 0 for v in (result.cost_usd, result.latency_ms)):
            raise ValueError("tier cost and latency must be finite and nonnegative")
        total_cost += result.cost_usd
        total_latency += result.latency_ms
        reasons = failures(result)
        selected, decided_by = result, tier.name
        if index == 0:
            first = result
            if policy.escalate_on_disagreement:
                reasons.append("disagreement check requires a second tier")
        elif index == 1 and policy.escalate_on_disagreement:
            if first.label is None or first.label != result.label:
                reasons.append(f"disagreement: {first.label!r} != {result.label!r}")
            elif not failures(first):
                selected, decided_by = first, tiers[0].name
                reasons = []
        last = index == len(tiers) - 1
        escalated = bool(reasons) and not last
        reason = "; ".join(reasons) if reasons else "policy satisfied"
        if selected is first and index == 1:
            reason = "agreement; first tier policy satisfied"
        if reasons and last:
            reason = "last tier; below policy"
        event = TraceEvent(
            run_id=run_id, step=step + index, kind=tier.kind, task=task,
            model=result.model, candidates=result.candidates, chosen=result.label,
            confidence=result.confidence, escalated=escalated, reason=reason,
            latency_ms=result.latency_ms, cost_usd=result.cost_usd,
            evidence_ids=result.evidence_ids, extra={"tier": tier.name, "policy_failures": reasons},
        )
        events.append(event)
        sink.emit(event)
        if not escalated:
            return Decision(selected.label, decided_by, sum(e.escalated for e in events),
                            total_cost, total_latency, tuple(events))
