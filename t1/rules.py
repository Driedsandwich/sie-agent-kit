"""Configuration-driven rule engine: ordered rules over a nested facts dict.

A rule is `{"name", "when": [conditions], "when_any": [conditions], "action"|"outcome", "reason"}`.
All `when` conditions must hold and, if given, at least one `when_any` condition. The first matching
rule decides; later matches are recorded as "also_matched" so an explanation can show every reason.
Reasons may reference facts as `{dotted.path}`. Rules never read a clock; the caller puts dates and
day counts into the facts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from .schema import RuleHit

_MISSING = object()
_OPS = {
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "gt": lambda a, b: a is not None and a > b,
    "ge": lambda a, b: a is not None and a >= b,
    "lt": lambda a, b: a is not None and a < b,
    "le": lambda a, b: a is not None and a <= b,
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
    "is_null": lambda a, b: a is None,
    "not_null": lambda a, b: a is not None,
}


def lookup(facts: Mapping[str, Any], path: str, default: Any = _MISSING) -> Any:
    cur: Any = facts
    for part in path.split("."):
        if isinstance(cur, Mapping) and part in cur:
            cur = cur[part]
        else:
            if default is _MISSING:
                raise KeyError(f"unknown fact: {path}")
            return default
    return cur


def _holds(cond: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    op = cond["op"]
    if op not in _OPS:
        raise ValueError(f"unknown operator: {op}")
    actual = lookup(facts, cond["fact"])
    expected = lookup(facts, cond["value_fact"]) if "value_fact" in cond else cond.get("value")
    return bool(_OPS[op](actual, expected))


def render(template: str, facts: Mapping[str, Any]) -> str:
    return re.sub(r"\{([a-z_][a-z0-9_.]*)\}", lambda m: str(lookup(facts, m.group(1), "?")), template)


@dataclass(frozen=True)
class Verdict:
    rule: str
    value: str          # the deciding rule's action / outcome
    reason: str
    hits: tuple[RuleHit, ...]


class RuleEngine:
    def __init__(self, config: Mapping[str, Any]):
        self.config = config
        self.sets: dict[str, list[dict]] = {k: list(v) for k, v in config["rule_sets"].items()}
        for name, rules in self.sets.items():
            seen: set[str] = set()
            for rule in rules:
                if rule["name"] in seen:
                    raise ValueError(f"duplicate rule name {rule['name']!r} in {name}")
                seen.add(rule["name"])
                if "action" not in rule and "outcome" not in rule:
                    raise ValueError(f"rule {rule['name']!r} needs an action or outcome")

    def evaluate(self, rule_set: str, facts: Mapping[str, Any]) -> Verdict:
        hits: list[RuleHit] = []
        decisive: tuple[str, str, str] | None = None
        for rule in self.sets[rule_set]:
            when = rule.get("when", [])
            any_of = rule.get("when_any", [])
            if all(_holds(c, facts) for c in when) and (not any_of or any(_holds(c, facts) for c in any_of)):
                value = rule.get("action") or rule["outcome"]
                reason = render(rule["reason"], facts)
                if decisive is None:
                    decisive = (rule["name"], value, reason)
                    hits.append(RuleHit(rule["name"], value, reason))
                elif when or any_of:      # a catch-all adds no information once something decided
                    hits.append(RuleHit(rule["name"], "also_matched:" + value, reason))
        if decisive is None:
            raise LookupError(f"no rule matched in set {rule_set!r}; add a catch-all rule")
        return Verdict(decisive[0], decisive[1], decisive[2], tuple(hits))
