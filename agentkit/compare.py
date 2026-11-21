"""Run several variants on the same scenarios and seeds and tabulate the results.

Typical variants: rules only, large LLM only, and the cascade. Rows carry the
numbers the demo shows (goal met, forbidden actions, cost, latency, escalations).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from .scenario import Scenario
from .trace import TraceSink


class Variant(Protocol):
    name: str

    def run(self, scenario: Scenario, sink: TraceSink) -> Mapping[str, Any]: ...   # returns final state


@dataclass(frozen=True)
class Row:
    variant: str
    scenario_id: str
    seed: int
    goal_met: bool
    forbidden_hits: int
    escalations: int
    large_model_calls: int
    cost_usd: float
    latency_ms: float
    fingerprint_ok: bool


def run_comparison(variants: Sequence[Variant], scenarios: Sequence[Scenario]) -> list[Row]:
    raise NotImplementedError


def to_markdown(rows: Sequence[Row]) -> str:
    raise NotImplementedError
