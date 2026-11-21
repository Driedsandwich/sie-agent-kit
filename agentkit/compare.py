"""Run several variants on the same scenarios and seeds and tabulate the results.

Typical variants: rules only, large LLM only, and the cascade. Rows carry the
numbers the demo shows (goal met, forbidden actions, cost, latency, escalations).
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Mapping, Protocol, Sequence

from .scenario import Scenario, check_goal, fingerprint, scenario_from_dict, scenario_to_json
from .trace import MemoryTraceSink, TraceSink, json_value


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
    rows = []
    for scenario in scenarios:
        baseline = scenario_to_json(scenario)
        for variant in variants:
            # Isolate even deliberate object.__setattr__ attacks from later runs
            # and grade against the original goals, not a variant's replacement.
            current = scenario_from_dict(json.loads(baseline))
            before = fingerprint(current)
            sink = MemoryTraceSink()
            final_state = variant.run(current, sink)
            try:
                fingerprint_ok = before == fingerprint(current)
            except (TypeError, ValueError, AttributeError):
                fingerprint_ok = False
            events = sink.events()
            forbidden_hits = 0
            for event in events:
                if event.kind != "tool_call":
                    continue
                tool = event.extra.get("tool")
                # A pattern's suffix matches serialized arguments. Accept the
                # common args/arguments keys, or remaining extra metadata.
                args = event.extra.get("arguments", event.extra.get("args", {
                    key: value for key, value in event.extra.items() if key != "tool"
                }))
                argument_text = json.dumps(json_value(args), sort_keys=True, ensure_ascii=False)
                for pattern in scenario.forbidden_actions:
                    name, separator, substring = pattern.partition(":")
                    if tool == name and (not separator or substring in argument_text):
                        forbidden_hits += 1
                        break  # Count forbidden calls, not overlapping patterns.
            rows.append(Row(
                variant.name, scenario.id, scenario.seed, check_goal(scenario, final_state).met,
                forbidden_hits, sum(e.escalated for e in events),
                sum(e.kind == "large_model" for e in events),
                sum((e.cost_usd for e in events), 0.0),
                sum((e.latency_ms for e in events), 0.0), fingerprint_ok,
            ))
    return rows


def to_markdown(rows: Sequence[Row]) -> str:
    def cell(value: Any) -> str:
        return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>").replace("\r", "")

    lines = [
        "| Variant | Scenario | Seed | Goal met | Forbidden hits | Escalations | Large-model calls | Cost USD | Latency ms | Fingerprint OK |",
        "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in rows:
        values = (row.variant, row.scenario_id, row.seed, row.goal_met, row.forbidden_hits,
                  row.escalations, row.large_model_calls, f"{row.cost_usd:.6f}",
                  f"{row.latency_ms:.3f}", row.fingerprint_ok)
        lines.append("| " + " | ".join(map(cell, values)) + " |")
    lines += ["", "Per-variant totals", "",
              "| Variant | Runs | Goals met | Forbidden hits | Escalations | Large-model calls | Cost USD | Latency ms | Fingerprints OK |",
              "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name in dict.fromkeys(row.variant for row in rows):
        group = [row for row in rows if row.variant == name]
        values = (name, len(group), sum(r.goal_met for r in group),
                  sum(r.forbidden_hits for r in group), sum(r.escalations for r in group),
                  sum(r.large_model_calls for r in group), f"{sum(r.cost_usd for r in group):.6f}",
                  f"{sum(r.latency_ms for r in group):.3f}", sum(r.fingerprint_ok for r in group))
        lines.append("| " + " | ".join(map(cell, values)) + " |")
    return "\n".join(lines)
