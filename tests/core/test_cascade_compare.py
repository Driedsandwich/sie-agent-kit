from dataclasses import replace

import pytest

from agentkit.cascade import EscalationPolicy, TierResult, run_cascade
from agentkit.compare import run_comparison, to_markdown
from agentkit.scenario import Predicate, Scenario, fingerprint
from agentkit.trace import Candidate, MemoryTraceSink, TraceEvent


class Tier:
    def __init__(self, name, result, kind="rule"):
        self.name, self.result, self.kind = name, result, kind
        self.calls = 0

    def decide(self, task, payload):
        self.calls += 1
        return self.result


GOOD = TierResult("a", 0.9, (Candidate("b", 0.1), Candidate("a", 0.9)),
                  cost_usd=0.01, latency_ms=2, evidence_ids=("e",), model="model")


def run(results, policy=EscalationPolicy()):
    tiers = [Tier(str(i), result, "rule" if i == 0 else "large_model") for i, result in enumerate(results)]
    sink = MemoryTraceSink()
    decision = run_cascade("task", {"text": "test"}, tiers, policy, sink, "run", 5)
    assert decision.events == sink.events()
    return decision, tiers


def test_accept_and_boundary():
    decision, tiers = run([GOOD, GOOD], EscalationPolicy(0.9, 0.8, max_cost_usd_per_item=0.01))
    assert decision.label == "a"
    assert decision.decided_by == "0"
    assert decision.escalations == 0
    assert tiers[1].calls == 0
    event, = decision.events
    assert event.reason == "policy satisfied"
    assert event.evidence_ids == ("e",) and event.step == 5
    assert event.model == "model"


@pytest.mark.parametrize("result,policy,reason", [
    (replace(GOOD, confidence=0.62), EscalationPolicy(), "confidence 0.62 < 0.80"),
    (replace(GOOD, candidates=(Candidate("a", 0.6), Candidate("b", 0.5))),
     EscalationPolicy(min_margin=0.2), "margin 0.10 < 0.20"),
    (GOOD, EscalationPolicy(max_cost_usd_per_item=0.005), "max_cost_usd_per_item"),
    (replace(GOOD, label=None), EscalationPolicy(), "missing label"),
    (replace(GOOD, candidates=()), EscalationPolicy(min_margin=0.1), "margin 0.00 < 0.10"),
])
def test_escalation_reasons(result, policy, reason):
    decision, tiers = run([result, GOOD], policy)
    assert decision.events[0].escalated
    assert reason in decision.events[0].reason
    assert not decision.events[1].escalated
    assert [t.calls for t in tiers] == [1, 1]
    assert decision.total_cost_usd == 0.02
    assert decision.total_latency_ms == 4


def test_last_tier_below_policy_and_empty_tiers():
    decision, _ = run([replace(GOOD, confidence=0.1)])
    assert decision.label == "a" and decision.escalations == 0
    assert decision.events[-1].reason == "last tier; below policy"
    with pytest.raises(ValueError, match="at least one"):
        run([])


def test_cumulative_budget():
    decision, _ = run([replace(GOOD, confidence=0.1), GOOD, GOOD],
                      EscalationPolicy(max_cost_usd_per_item=0.015))
    assert "cost 0.020000" in decision.events[1].reason
    assert decision.events[-1].reason == "last tier; below policy"
    assert decision.total_cost_usd == 0.03


def test_disagreement_confirmation_accepts_first():
    decision, tiers = run([GOOD, replace(GOOD, confidence=0.2), GOOD],
                          EscalationPolicy(escalate_on_disagreement=True))
    assert decision.decided_by == "0"
    assert decision.escalations == 1 and decision.total_cost_usd == 0.02
    assert "requires a second tier" in decision.events[0].reason
    assert "agreement" in decision.events[1].reason
    assert tiers[2].calls == 0


def test_disagreement_escalates_and_can_fallback():
    different = replace(GOOD, label="b")
    decision, _ = run([GOOD, different, GOOD], EscalationPolicy(escalate_on_disagreement=True))
    assert decision.decided_by == "2" and decision.escalations == 2
    assert "disagreement" in decision.events[1].reason
    decision, _ = run([GOOD, different], EscalationPolicy(escalate_on_disagreement=True))
    assert decision.label == "b" and decision.events[-1].reason == "last tier; below policy"


def test_confirmation_cost_and_failed_first():
    decision, _ = run([GOOD, GOOD], EscalationPolicy(escalate_on_disagreement=True,
                                                  max_cost_usd_per_item=0.015))
    assert decision.decided_by == "1"
    assert decision.events[-1].reason == "last tier; below policy"
    decision, _ = run([replace(GOOD, confidence=0.1), GOOD],
                      EscalationPolicy(escalate_on_disagreement=True))
    assert decision.decided_by == "1"


def test_comparison_tampering_and_isolation():
    scenario = Scenario("s", 7, "w", {}, (Predicate("ok", "eq", True),), ())
    before = fingerprint(scenario)

    class Tamper:
        name = "tamper"

        def run(self, scenario, sink):
            object.__setattr__(scenario, "goal", ())
            return {"ok": False}

    class Honest:
        name = "honest"

        def run(self, scenario, sink):
            assert scenario.goal
            with pytest.raises(TypeError):
                scenario.initial_state["ok"] = True
            return {"ok": True}

    bad, good = run_comparison([Tamper(), Honest()], [scenario])
    assert not bad.fingerprint_ok and not bad.goal_met
    assert good.fingerprint_ok and good.goal_met
    assert fingerprint(scenario) == before


def test_comparison_accounting_forbidden_patterns_and_markdown():
    scenario = Scenario("s|x", 7, "w", {}, (), ("delete", "send:secret", "send:secret text"))

    class Variant:
        name = "v|x"

        def run(self, scenario, sink):
            for index, (kind, extra) in enumerate([
                ("tool_call", {"tool": "delete"}),
                ("tool_call", {"tool": "send", "args": {"body": "secret text"}}),
                ("tool_call", {"tool": "send", "arguments": {"body": "public"}}),
                ("rule", {"tool": "delete"}),
                ("large_model", {}),
            ]):
                sink.emit(TraceEvent("run", index, kind, "task", extra=extra,
                                     cost_usd=0.1, latency_ms=2, escalated=index == 0))
            return {}

    row, = run_comparison([Variant()], [scenario])
    assert row.forbidden_hits == 2
    assert (row.escalations, row.large_model_calls, row.cost_usd, row.latency_ms) == (1, 1, 0.5, 10)
    markdown = to_markdown([row, row])
    assert "v\\|x" in markdown and "s\\|x" in markdown
    assert "Per-variant totals" in markdown
    assert "| v\\|x | 2 | 2 | 4 | 2 | 2 | 1.000000 | 20.000 | 2 |" in markdown
    assert "Variant" in to_markdown([])
