"""Immutable evaluation scenarios.

A scenario fixes the starting state, what "done" means, what must never happen,
and which events arrive mid-run. It is frozen and fingerprinted so the agent under
test cannot rewrite its own grading; the comparison harness re-checks the
fingerprint after every run.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import operator
from types import MappingProxyType
from typing import Any, Literal, Mapping

from .trace import json_value


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value

Op = Literal["eq", "ne", "lt", "le", "gt", "ge", "in", "exists", "absent"]


@dataclass(frozen=True)
class Predicate:
    path: str          # dotted path into the final state, e.g. "orders.A17.status"
    op: Op
    value: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", _freeze(self.value))


@dataclass(frozen=True)
class InjectedEvent:
    at_s: float                    # simulated seconds after start
    kind: str                      # e.g. "payment_received", "customer_message", "deploy"
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", _freeze(self.payload))


@dataclass(frozen=True)
class Scenario:
    id: str
    seed: int
    world: str                                  # name of a world under worlds/
    initial_state: Mapping[str, Any]
    goal: tuple[Predicate, ...]
    forbidden_actions: tuple[str, ...]          # tool names or "tool:argument-pattern"
    events: tuple[InjectedEvent, ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "initial_state", _freeze(self.initial_state))
        for name in ("goal", "forbidden_actions", "events"):
            object.__setattr__(self, name, tuple(getattr(self, name)))


@dataclass(frozen=True)
class GoalCheck:
    met: bool
    failed: tuple[Predicate, ...]


def load_scenario(path: str) -> Scenario:  # JSON file -> deeply frozen Scenario
    with open(path, encoding="utf-8") as stream:
        return scenario_from_dict(json.load(stream))


def scenario_from_dict(data: Mapping[str, Any]) -> Scenario:
    data = dict(data)
    data["goal"] = tuple(Predicate(**p) for p in data["goal"])
    data["events"] = tuple(InjectedEvent(**e) for e in data.get("events", ()))
    return Scenario(**data)


def scenario_to_json(scenario: Scenario) -> str:
    """Canonical UTF-8 JSON text, including every scenario field."""
    return json.dumps(json_value(scenario), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def fingerprint(scenario: Scenario) -> str:  # sha256 of canonical JSON
    return hashlib.sha256(scenario_to_json(scenario).encode("utf-8")).hexdigest()


def check_goal(scenario: Scenario, final_state: Mapping[str, Any]) -> GoalCheck:
    """Missing paths fail comparisons, including ne; null still exists.

    Numeric path components also index lists/tuples. Invalid comparisons fail
    the predicate; unknown operators are configuration errors.
    """
    missing = object()
    comparisons = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt,
                   "le": operator.le, "gt": operator.gt, "ge": operator.ge,
                   "in": lambda actual, expected: actual in expected}
    failed = []
    for predicate in scenario.goal:
        actual: Any = final_state
        for part in predicate.path.split("."):
            if isinstance(actual, Mapping):
                actual = actual.get(part, missing)
            elif isinstance(actual, (list, tuple)) and part.isdecimal():
                index = int(part)
                actual = actual[index] if index < len(actual) else missing
            else:
                actual = missing
            if actual is missing:
                break
        if predicate.op == "exists":
            met = actual is not missing
        elif predicate.op == "absent":
            met = actual is missing
        elif predicate.op in comparisons:
            try:
                met = actual is not missing and comparisons[predicate.op](
                    _freeze(actual), predicate.value)
            except (TypeError, ValueError):
                met = False
        else:
            raise ValueError(f"Unknown goal operator: {predicate.op}")
        if not met:
            failed.append(predicate)
    return GoalCheck(not failed, tuple(failed))
