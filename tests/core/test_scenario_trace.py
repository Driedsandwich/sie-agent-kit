import dataclasses
import hashlib
import json
import os
import subprocess
import sys

import pytest

from agentkit.scenario import (InjectedEvent, Predicate, Scenario, check_goal, fingerprint,
                               load_scenario, scenario_from_dict, scenario_to_json)
from agentkit.trace import Candidate, JsonlTraceSink, MemoryTraceSink, TraceEvent, load_jsonl, summarize


def scenario_data():
    return {"id": "case", "seed": 7, "world": "support", "description": "日本語",
            "initial_state": {"nested": [{"value": [1, 2]}]},
            "goal": [{"path": "result", "op": "eq", "value": {"labels": ["a"]}}],
            "forbidden_actions": ["delete"],
            "events": [{"at_s": 1.5, "kind": "arrival", "payload": {"items": [{"id": 1}]}}]}


def test_deeply_frozen_loading(tmp_path):
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(scenario_data()), encoding="utf-8")
    scenario = load_scenario(path)
    assert isinstance(scenario.initial_state["nested"], tuple)
    assert isinstance(scenario.goal[0].value["labels"], tuple)
    for mapping in (scenario.initial_state, scenario.initial_state["nested"][0],
                    scenario.goal[0].value, scenario.events[0].payload["items"][0]):
        with pytest.raises(TypeError):
            mapping["new"] = 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        scenario.seed = 99
    assert json.loads(scenario_to_json(scenario)) == scenario_data()


def test_fingerprint_canonical_and_process_stable():
    data = scenario_data()
    scenario = scenario_from_dict(data)
    digest = fingerprint(scenario)
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert digest == hashlib.sha256(canonical.encode()).hexdigest()
    assert fingerprint(scenario_from_dict(dict(reversed(list(data.items()))))) == digest
    script = ("import json,sys; from agentkit.scenario import fingerprint, scenario_from_dict; "
              "print(fingerprint(scenario_from_dict(json.loads(sys.argv[1]))))")
    for seed in ("1", "2"):
        actual = subprocess.check_output([sys.executable, "-c", script, json.dumps(data)],
                                         env={**os.environ, "PYTHONHASHSEED": seed}, text=True).strip()
        assert actual == digest


@pytest.mark.parametrize("field,value", [
    ("id", "new"), ("seed", 8), ("world", "new"), ("description", "new"),
    ("initial_state", {"nested": [{"value": [1, 3]}]}),
    ("goal", [{"path": "result", "op": "ne", "value": {"labels": ["a"]}}]),
    ("forbidden_actions", ["delete:customer"]),
    ("events", [{"at_s": 2, "kind": "arrival", "payload": {"items": [{"id": 1}]}}]),
])
def test_every_field_changes_fingerprint(field, value):
    data = scenario_data()
    before = fingerprint(scenario_from_dict(data))
    data[field] = value
    assert fingerprint(scenario_from_dict(data)) != before


@pytest.mark.parametrize("op,expected,good,bad", [
    ("eq", 3, 3, 4), ("ne", 3, 4, 3), ("lt", 3, 2, 3),
    ("le", 3, 3, 4), ("gt", 3, 4, 3), ("ge", 3, 3, 2),
    ("in", [2, 3], 3, 4),
])
def test_comparison_operators(op, expected, good, bad):
    predicate = Predicate("a.b.0", op, expected)
    scenario = Scenario("s", 0, "w", {}, (predicate,), ())
    assert check_goal(scenario, {"a": {"b": [good]}}).met
    assert check_goal(scenario, {"a": {"b": [bad]}}).failed == (predicate,)
    assert not check_goal(scenario, {}).met


@pytest.mark.parametrize("op,present,met", [
    ("exists", True, True), ("exists", False, False),
    ("absent", True, False), ("absent", False, True),
])
def test_presence_operators(op, present, met):
    scenario = Scenario("s", 0, "w", {}, (Predicate("a", op),), ())
    assert check_goal(scenario, {"a": None} if present else {}).met is met


def test_nested_equality_invalid_comparison_and_empty_goal():
    scenario = scenario_from_dict(scenario_data())
    assert check_goal(scenario, {"result": {"labels": ["a"]}}).met
    assert not check_goal(dataclasses.replace(scenario, goal=(Predicate("a", "lt", 1),)), {"a": None}).met
    assert check_goal(dataclasses.replace(scenario, goal=()), {}).met
    with pytest.raises(ValueError, match="operator"):
        check_goal(dataclasses.replace(scenario, goal=(Predicate("a", "invalid"),)), {})


def test_direct_construction_copies_mutable_inputs():
    state = {"items": [1]}
    scenario = Scenario("s", 0, "w", state, [], [], [InjectedEvent(0, "x", state)])
    state["items"].append(2)
    assert scenario.initial_state["items"] == (1,)
    assert scenario.events[0].payload["items"] == (1,)


def test_jsonl_round_trip_append_and_summary(tmp_path):
    first = TraceEvent("a", 1, "small_model", "classify", candidates=(Candidate("yes", 0.7),),
                       evidence_ids=("e1",), escalated=True, cost_usd=0.01, latency_ms=2,
                       extra={"z": [1, {"日本語": True}], "a": None})
    second = TraceEvent("a", 2, "large_model", "classify", chosen="yes", cost_usd=0.2, latency_ms=4)
    path = tmp_path / "trace.jsonl"
    sink = JsonlTraceSink(path)
    assert sink.events() == ()
    sink.emit(first)
    prefix = path.read_bytes()
    JsonlTraceSink(path).emit(second)
    assert path.read_bytes().startswith(prefix)
    assert load_jsonl(path) == [first, second]
    assert list(sink.events("a")) == [first, second]
    assert not sink.events("missing")
    for line in path.read_text().splitlines():
        data = json.loads(line)
        assert list(data) == sorted(data)
        assert isinstance(data["candidates"], list)
    memory = MemoryTraceSink()
    memory.emit(first)
    snapshot = memory.events()
    memory.emit(second)
    assert snapshot == (first,)
    summary = summarize(memory.events())
    assert (summary.run_id, summary.steps, summary.escalations, summary.large_model_calls) == ("a", 2, 1, 1)
    assert summary.total_cost_usd == pytest.approx(0.21)
    assert summary.total_latency_ms == 6
    assert summarize([]).steps == 0
    with pytest.raises(ValueError):
        summarize([first, dataclasses.replace(second, run_id="b")])
