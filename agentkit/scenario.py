"""Immutable evaluation scenarios.

A scenario fixes the starting state, what "done" means, what must never happen,
and which events arrive mid-run. It is frozen and fingerprinted so the agent under
test cannot rewrite its own grading; the comparison harness re-checks the
fingerprint after every run.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping

Op = Literal["eq", "ne", "lt", "le", "gt", "ge", "in", "exists", "absent"]


@dataclass(frozen=True)
class Predicate:
    path: str          # dotted path into the final state, e.g. "orders.A17.status"
    op: Op
    value: Any = None


@dataclass(frozen=True)
class InjectedEvent:
    at_s: float                    # simulated seconds after start
    kind: str                      # e.g. "payment_received", "customer_message", "deploy"
    payload: Mapping[str, Any]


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


@dataclass(frozen=True)
class GoalCheck:
    met: bool
    failed: tuple[Predicate, ...]


def load_scenario(path: str) -> Scenario:  # JSON file -> deeply frozen Scenario
    raise NotImplementedError


def fingerprint(scenario: Scenario) -> str:  # sha256 of canonical JSON
    raise NotImplementedError


def check_goal(scenario: Scenario, final_state: Mapping[str, Any]) -> GoalCheck:
    raise NotImplementedError
