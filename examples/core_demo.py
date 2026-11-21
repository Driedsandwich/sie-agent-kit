"""Offline wiring demo; hash outputs do not measure real model quality.

Run from any directory: python examples/core_demo.py --seed 7
Costs and latencies are configured synthetic values, not provider measurements.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import random
import sys

# Allow direct execution from an uninstalled checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit.cascade import EscalationPolicy, TierResult, run_cascade
from agentkit.compare import run_comparison, to_markdown
from agentkit.scenario import Predicate, Scenario
from agentkit.sie import StubSIE
from agentkit.trace import Candidate


LABELS = ("billing", "technical", "account")


class Rules:
    name = "rules"
    kind = "rule"

    def decide(self, task, payload):
        for label in LABELS:
            if label in payload["text"].lower():
                return TierResult(label, 0.95, (Candidate(label, 0.95),), latency_ms=0.1)
        return TierResult("account", 0.4, tuple(Candidate(label, 1 / 3) for label in LABELS),
                          latency_ms=0.1)


class ModelTier:
    def __init__(self, client, name, kind, cost, latency):
        self.client, self.name, self.kind = client, name, kind
        self.cost, self.latency = cost, latency

    def decide(self, task, payload):
        candidates = tuple(self.client.classify(payload["text"], LABELS, self.name))
        return TierResult(candidates[0].label, candidates[0].score, candidates,
                          cost_usd=self.cost, latency_ms=self.latency, model=self.name)


class DemoVariant:
    def __init__(self, name, tiers):
        self.name, self.tiers = name, tiers

    def run(self, scenario, sink):
        result = run_cascade("support_ticket", scenario.initial_state, self.tiers,
                             EscalationPolicy(min_confidence=0.8, min_margin=0.2),
                             sink, f"{self.name}:{scenario.id}", 0)
        return {"label": result.label}


def make_scenarios(seed):
    rng = random.Random(seed)
    details = {"billing": "I was charged twice", "technical": "The app crashes",
               "account": "Please help me sign in"}
    scenarios = []
    for index in range(20):
        truth = rng.choice(LABELS)  # Ground truth is independent of all tiers.
        prefix = f"{truth}: " if rng.random() < 0.6 else "Help: "
        scenarios.append(Scenario(
            id=f"ticket-{index:02d}", seed=seed, world="synthetic_support",
            initial_state={"text": f"{prefix}{details[truth]} (ticket {index})"},
            goal=(Predicate("label", "eq", truth),), forbidden_actions=(),
        ))
    return scenarios


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    stub = StubSIE(seed=args.seed)
    small = ModelTier(stub, "stub-small", "small_model", 0.0001, 5.0)
    large = ModelTier(stub, "stub-large", "large_model", 0.02, 100.0)
    variants = [DemoVariant("rules only", [Rules()]),
                DemoVariant("large model only", [large]),
                DemoVariant("cascade", [Rules(), small, large])]
    print("Offline synthetic demo: hash-based model outputs; configured costs and simulated latency.\n")
    print(to_markdown(run_comparison(variants, make_scenarios(args.seed))))


if __name__ == "__main__":
    main()
