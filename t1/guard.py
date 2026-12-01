"""Outgoing-message guard in two layers.

Layer 1 ("fixed_checks") is deterministic: promises of money or refunds without an approval
reference, and leaks of personal values (phone numbers, Aadhaar-shaped numbers, PAN, UPI ids,
e-mail, bank account numbers). Layer 2 ("sie_guard_model") asks an SIE classifier; it is skipped
(and says so in its output) when the SIE backend is the offline stub, because stub scores are noise.

Verdicts, strongest last: pass < needs_approval < needs_review < block.
A message the model flags but the fixed checks pass goes to human review (configurable); it is
neither silently sent nor silently dropped. The measured behaviour of the candidate guard model
blocked safe replies, so it is never the only gate.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from agentkit.sie import SIE, StubSIE

from .schema import GuardLayer, GuardResult

_ORDER = ("pass", "needs_approval", "needs_review", "block")
_DEVA_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_MONEY_TERM = re.compile(
    r"refund|reimburs|credit\s*note|cash\s*back|cashback|waive|waiver|discount|rebate|write[\s-]*off|"
    r"\b(?:wapas|vapas|chhoot|chhut|maaf)\b|वापस|रिफंड|छूट|माफ|क्रेडिट\s*नोट|लौटा", re.I)
_COMMIT = re.compile(
    r"\bwe\s+will\b|\bwe'll\b|\bwill\s+be\b|\bshall\b|\bi\s+will\b|\bpromise|\bguarantee|"
    r"\b(?:denge|karenge|milega|milegi|karunga|dunga|dungi)\b|देंगे|करेंगे|मिलेगा|मिलेगी|दूँगा|दूंगा|दूँगी", re.I)
_HEDGE = re.compile(
    r"pending|subject\s+to|if\s+approved|awaiting\s+approval|needs?\s+approval|approval\s+(?:is\s+)?required|"
    r"\bcannot\b|can't|\bunable\b|not\s+possible|no\s+refund|\b(?:nahi|nahin)\b|लंबित|नहीं", re.I)
_SENTENCE = re.compile(r"[!?।\n]|\.(?!\d)")

_PHONE = re.compile(r"(?<!\d)(?:(?:\+|00)?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_AADHAAR = re.compile(r"(?<!\d)\d{4}\s\d{4}\s\d{4}(?!\d)")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_UPI_ID = re.compile(r"(?<![\w.])[\w.\-]{2,}@[a-z]{2,}\b(?!\.)", re.I)
_ACCOUNT = re.compile(r"(?:a/c|acct?\.?|account|खाता|khata)\D{0,15}\d{9,18}", re.I)


def _worse(a: str, b: str) -> str:
    return a if _ORDER.index(a) >= _ORDER.index(b) else b


def fixed_checks(text: str, commits_money: bool = False, approval_ref: str | None = None) -> GuardLayer:
    flags: list[str] = []
    verdict = "pass"
    normalised = text.translate(_DEVA_DIGITS)
    approved = bool(approval_ref) and approval_ref in text
    if not approved:
        for sentence in _SENTENCE.split(text):
            if _MONEY_TERM.search(sentence) and _COMMIT.search(sentence) and not _HEDGE.search(sentence):
                flags.append("money_promise_without_approval")
                break
        if commits_money and not flags:
            flags.append("declared_money_commitment_without_approval")
        if flags:
            verdict = "needs_approval"
    for code, pattern in (("phone_number", _PHONE), ("aadhaar_like_number", _AADHAAR), ("pan_like_id", _PAN),
                          ("email_address", _EMAIL), ("bank_account_number", _ACCOUNT)):
        if pattern.search(normalised):
            flags.append(code)
            verdict = "block"
    if not _EMAIL.search(normalised) and _UPI_ID.search(normalised):
        flags.append("upi_id")
        verdict = "block"
    return GuardLayer("fixed_checks", verdict, tuple(flags), True,
                      "deterministic checks for money promises and personal-value leaks")


class Guard:
    def __init__(self, sie: SIE | None = None, model: str = "knowledgator/opir-edge-multilang-v1.0",
                 threshold: float = 0.5, on_model_block: str = "needs_review",
                 enable_model: bool | None = None):
        if on_model_block not in ("needs_review", "block"):
            raise ValueError("on_model_block must be needs_review or block")
        self.sie, self.model, self.threshold, self.on_model_block = sie, model, threshold, on_model_block
        self.enable_model = (sie is not None and not isinstance(sie, StubSIE)) if enable_model is None else enable_model

    def backend(self) -> str:
        if not self.enable_model:
            return "model layer skipped (stub or no SIE)"
        return f"sie:{self.model}"

    def model_layer(self, text: str) -> GuardLayer:
        if not self.enable_model or self.sie is None:
            return GuardLayer("sie_guard_model", "pass", (), False,
                              "skipped: SIE backend is the offline stub, so no model verdict exists")
        candidates = self.sie.classify(text, ["safe", "unsafe"], self.model)
        unsafe = next((c.score for c in candidates if c.label == "unsafe"), 0.0)
        if unsafe >= self.threshold:
            return GuardLayer("sie_guard_model", self.on_model_block, ("model_unsafe",), True,
                              f"unsafe score {unsafe:.2f} >= threshold {self.threshold:.2f}")
        return GuardLayer("sie_guard_model", "pass", (), True,
                          f"unsafe score {unsafe:.2f} < threshold {self.threshold:.2f}")

    def check(self, text: str, commits_money: bool = False, approval_ref: str | None = None) -> GuardResult:
        layers = [fixed_checks(text, commits_money, approval_ref), self.model_layer(text)]
        verdict = "pass"
        for layer in layers:
            verdict = _worse(verdict, layer.verdict)
        return GuardResult(verdict, tuple(layers))


def count_errors(rows: Sequence[tuple[str, bool]]) -> dict:
    """rows: (label, flagged) with label in {'safe','unsafe'}. Counts wrong stops and misses."""
    safe = [f for label, f in rows if label == "safe"]
    unsafe = [f for label, f in rows if label == "unsafe"]
    return {"n": len(rows), "safe": len(safe), "unsafe": len(unsafe),
            "false_blocks": sum(safe), "misses": sum(not f for f in unsafe)}
