"""Typed records and the output JSON Schema for the Track-1 pipeline.

Money is always an integer number of paise. Nothing here reads a clock or measures time,
so the same input always serialises to the same JSON.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentkit.surface.validation import ValidationError, check_schema, validate
from agentkit.trace import json_value

SCHEMA_VERSION = "t1.output.v1"

FORMS = ("text", "voice", "photo", "pdf")
LANGUAGES = ("en", "hi-Deva", "hi-Latn", "unknown")
INTENTS = ("payment_notice", "payment_promise", "discount_request", "hold_request", "other")
ACTIONS = ("reconcile", "record_promise", "ask_clarification", "hold_for_human", "no_action")
REMINDER_ACTIONS = ("send_reminder", "no_reminder", "handoff_to_human")
MATCH_STATUSES = ("matched", "ambiguous", "no_match", "not_applicable")
GUARD_VERDICTS = ("pass", "needs_approval", "needs_review", "block")
OUTBOUND_STATUSES = ("ready_to_send", "pending_approval", "pending_review", "blocked", "not_sent")


@dataclass(frozen=True)
class InputItem:
    id: str
    form: str                       # one of FORMS
    origin: str                     # e.g. "upi_narration", "voice_note", "payment_screenshot"
    language_hint: str = "unknown"
    text: str | None = None         # for form == "text"
    media_ref: str | None = None    # opaque name of the audio/image/PDF; never read from disk here
    received_on: str | None = None  # ISO date supplied by the caller (world clock)


@dataclass(frozen=True)
class IntakeInfo:
    item_id: str
    form: str
    language: str
    text: str
    method: str                     # "direct" | "preprocessed" | "sie"
    model: str | None = None        # which model produced the text (None for typed text)
    processed_at: str | None = None  # as recorded in the preprocessed file, never "now"
    note: str = ""


@dataclass(frozen=True)
class ExtractedRecord:
    intent: str
    confidence: float
    payer_name: str | None = None
    amount_paise: int | None = None
    currency: str = "INR"
    date: str | None = None         # payment or promise date, ISO
    promise_due: str | None = None  # ISO
    reference: str | None = None
    quantities: tuple[dict, ...] = ()
    cues: tuple[str, ...] = ()      # e.g. "bereavement"
    evidence: tuple[dict, ...] = ()
    tiers: tuple[str, ...] = ()     # which extraction tiers contributed


@dataclass(frozen=True)
class MatchCandidate:
    party_id: str
    name: str
    score: float
    parts: dict = field(default_factory=dict)


@dataclass(frozen=True)
class MatchResult:
    query: str | None
    status: str                     # one of MATCH_STATUSES
    confidence: float
    party_id: str | None
    margin: float
    reason: str
    candidates: tuple[MatchCandidate, ...] = ()
    invoice_id: str | None = None
    invoice_note: str = ""


@dataclass(frozen=True)
class RuleHit:
    rule: str
    outcome: str
    reason: str


@dataclass(frozen=True)
class ReminderDecision:
    action: str                     # one of REMINDER_ACTIONS
    rule: str
    reason: str


@dataclass(frozen=True)
class Decision:
    action: str                     # one of ACTIONS
    rule: str
    reason: str
    rules_fired: tuple[RuleHit, ...]
    reminder: ReminderDecision
    history_basis: tuple[dict, ...] = ()
    facts: dict = field(default_factory=dict)


@dataclass(frozen=True)
class GuardLayer:
    name: str
    verdict: str
    flags: tuple[str, ...] = ()
    ran: bool = True
    detail: str = ""


@dataclass(frozen=True)
class GuardResult:
    verdict: str                    # one of GUARD_VERDICTS
    layers: tuple[GuardLayer, ...]


@dataclass(frozen=True)
class OutboundMessage:
    language: str
    text: str
    template: str
    commits_money: bool
    guard: GuardResult
    requires_approval: bool
    status: str                     # one of OUTBOUND_STATUSES
    approval_id: str | None = None


@dataclass(frozen=True)
class T1Output:
    schema_version: str
    case_id: str
    domain: str
    input: InputItem
    intake: IntakeInfo
    record: ExtractedRecord
    match: MatchResult
    decision: Decision
    outbound: OutboundMessage
    trace: tuple[dict, ...] = ()
    backends: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return json_value(self)


# --- JSON Schema (only keywords supported by agentkit.surface.validation) -----------------------
def _s(*enum: str) -> dict:
    return {"type": "string", "enum": list(enum)}


_STR_OR_NULL = {"type": ["string", "null"]}
_INT_OR_NULL = {"type": ["integer", "null"]}
_FLOAT01 = {"type": "number", "minimum": 0, "maximum": 1}

OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "T1 pipeline output",
    "type": "object",
    "required": ["schema_version", "case_id", "domain", "input", "intake", "record", "match",
                 "decision", "outbound", "trace", "backends"],
    "properties": {
        "schema_version": {"type": "string", "enum": [SCHEMA_VERSION]},
        "case_id": {"type": "string", "minLength": 1},
        "domain": {"type": "string", "minLength": 1},
        "input": {"type": "object", "required": ["id", "form", "origin"], "properties": {
            "id": {"type": "string"}, "form": _s(*FORMS), "origin": {"type": "string"},
            "language_hint": _s(*LANGUAGES), "text": _STR_OR_NULL, "media_ref": _STR_OR_NULL,
            "received_on": _STR_OR_NULL}},
        "intake": {"type": "object", "required": ["item_id", "form", "language", "text", "method"],
                   "properties": {
                       "item_id": {"type": "string"}, "form": _s(*FORMS), "language": _s(*LANGUAGES),
                       "text": {"type": "string"}, "method": _s("direct", "preprocessed", "sie"),
                       "model": _STR_OR_NULL, "processed_at": _STR_OR_NULL, "note": {"type": "string"}}},
        "record": {"type": "object", "required": ["intent", "confidence", "evidence"], "properties": {
            "intent": _s(*INTENTS), "confidence": _FLOAT01, "payer_name": _STR_OR_NULL,
            "amount_paise": _INT_OR_NULL, "currency": {"type": "string"}, "date": _STR_OR_NULL,
            "promise_due": _STR_OR_NULL, "reference": _STR_OR_NULL,
            "quantities": {"type": "array", "items": {"type": "object"}},
            "cues": {"type": "array", "items": {"type": "string"}},
            "evidence": {"type": "array", "items": {"type": "object", "required": ["field", "value"]}},
            "tiers": {"type": "array", "items": {"type": "string"}}}},
        "match": {"type": "object", "required": ["status", "confidence", "reason", "candidates"],
                  "properties": {
                      "query": _STR_OR_NULL, "status": _s(*MATCH_STATUSES), "confidence": _FLOAT01,
                      "party_id": _STR_OR_NULL, "margin": {"type": "number"}, "reason": {"type": "string"},
                      "invoice_id": _STR_OR_NULL, "invoice_note": {"type": "string"},
                      "candidates": {"type": "array", "items": {
                          "type": "object", "required": ["party_id", "name", "score"], "properties": {
                              "party_id": {"type": "string"}, "name": {"type": "string"},
                              "score": {"type": "number"}, "parts": {"type": "object"}}}}}},
        "decision": {"type": "object", "required": ["action", "rule", "reason", "rules_fired", "reminder"],
                     "properties": {
                         "action": _s(*ACTIONS), "rule": {"type": "string", "minLength": 1},
                         "reason": {"type": "string", "minLength": 1},
                         "rules_fired": {"type": "array", "items": {
                             "type": "object", "required": ["rule", "outcome", "reason"]}},
                         "reminder": {"type": "object", "required": ["action", "rule", "reason"],
                                      "properties": {"action": _s(*REMINDER_ACTIONS),
                                                     "rule": {"type": "string"}, "reason": {"type": "string"}}},
                         "history_basis": {"type": "array", "items": {"type": "object"}},
                         "facts": {"type": "object"}}},
        "outbound": {"type": "object", "required": ["language", "text", "guard", "requires_approval", "status"],
                     "properties": {
                         "language": _s(*LANGUAGES), "text": {"type": "string", "minLength": 1},
                         "template": {"type": "string"}, "commits_money": {"type": "boolean"},
                         "requires_approval": {"type": "boolean"}, "status": _s(*OUTBOUND_STATUSES),
                         "approval_id": _STR_OR_NULL,
                         "guard": {"type": "object", "required": ["verdict", "layers"], "properties": {
                             "verdict": _s(*GUARD_VERDICTS),
                             "layers": {"type": "array", "minItems": 1, "items": {
                                 "type": "object", "required": ["name", "verdict", "ran"], "properties": {
                                     "name": {"type": "string"}, "verdict": _s(*GUARD_VERDICTS),
                                     "flags": {"type": "array", "items": {"type": "string"}},
                                     "ran": {"type": "boolean"}, "detail": {"type": "string"}}}}}}}},
        "trace": {"type": "array", "items": {"type": "object", "required": ["step", "kind", "task"]}},
        "backends": {"type": "object"},
    },
}


def validate_output(data: Any) -> None:
    """Raise ValidationError when `data` does not satisfy OUTPUT_SCHEMA."""
    validate(data, OUTPUT_SCHEMA, "output")


def write_json_schema(path: str | Path) -> None:
    check_schema(OUTPUT_SCHEMA)
    Path(path).write_text(json.dumps(OUTPUT_SCHEMA, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                          encoding="utf-8")


__all__ = ["ValidationError", "OUTPUT_SCHEMA", "validate_output", "write_json_schema", "SCHEMA_VERSION"]
