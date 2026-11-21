import dataclasses

import pytest

from agentkit import cascade, compare, evidence, scenario, trace
from agentkit.mockkit import FaultPlan, Response
from agentkit.surface import ToolSpec


@pytest.mark.parametrize("cls", [
    trace.TraceEvent, trace.Candidate, trace.RunSummary, evidence.Evidence, evidence.Locator,
    scenario.Scenario, scenario.Predicate, scenario.InjectedEvent, cascade.TierResult,
    cascade.EscalationPolicy, cascade.Decision, compare.Row, FaultPlan, Response, ToolSpec,
])
def test_records_are_frozen(cls):
    assert dataclasses.is_dataclass(cls)
    assert cls.__dataclass_params__.frozen
