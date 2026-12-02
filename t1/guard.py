"""Outgoing-message guard in two layers.

Layer 1 ("fixed_checks") is deterministic: promises of money or refunds without an approval
reference, and leaks of personal values (phone numbers, Aadhaar-shaped numbers, PAN, UPI ids,
e-mail, bank account numbers). Layer 2 ("sie_guard_model") asks an SIE zero-shot classifier whether the text breaks the shop's
rules. The model name, the label texts and a threshold per label come from the domain config
(`ModelSpec`, `load_spec`); the layer is skipped (and says so in its output) when the SIE backend is the
offline stub, because stub scores are noise. Two request shapes are supported through the plain
`SIE.classify` call: "joint" (all labels in one call; scores compete) and "per_label" (one call per risk
label; each score stands alone).

Layer 3 ("decision_consistency") is deterministic too and compares the message with the decision that came before it:
a reply must not say a payment was received, credited or applied to an invoice when the rules decided that the
payer is unknown or unclear, that a promise (not a payment) was noted, or that a person must look at it. The model
label `payment_confirmation` is not a risk label (a correct reply may confirm a payment), so only this layer, which
sees the decision, can tell a true confirmation from a wrong one.

Verdicts, strongest last: pass < needs_approval < needs_review < block.
A message the model flags but the fixed checks pass goes to human review (configurable); it is
neither silently sent nor silently dropped. A guard model measured earlier blocked safe replies, so it is
never the only gate.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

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


def _nfc(pattern: str) -> str:
    """Devanagari nukta letters can be typed precomposed or as base + nukta; compare in one form."""
    return unicodedata.normalize("NFC", pattern)


_NEG = re.compile(r"\bnot\b|n't\b|\bcannot\b|\bunable\b|\b(?:nahi|nahin)\b|नहीं", re.I)
# A claim that the money was booked against an invoice or account (always wrong when the decision did not reconcile it).
_APPLIED = re.compile(_nfc(
    r"\b(?:applied|adjusted|credited|reconciled|settled|booked)\b|\badded\s+to\s+(?:your\s+)?(?:account|invoice)|"
    r"\bjod\s+(?:diye|diya)\b|\bjama\s+(?:ho|kar)|जोड़\s+(?:दिए|दिया)|जमा\s+(?:हो|कर)"), re.I)
# A claim that a payment or an amount of money arrived: the object must be money. "received your message" is not one.
_CUR = r"(?:rs\.?|inr|₹)\s*[\d,.]+"
_RECEIPT = re.compile(_nfc(
    r"\b(?:received|got)\s+(?:your\s+|the\s+|a\s+|an\s+)?(?:payment|amount|money|transfer|" + _CUR + r"|\d)|"
    r"\bpayment\s+(?:of\s+[^.!?]{0,30}?)?(?:has\s+been\s+|was\s+|is\s+)?(?:received|confirmed|successful|done)|"
    r"\bthank\s+you\s+for\s+(?:the|your)\s+payment|\bpaid\s+in\s+full|"
    r"(?:\bpayment|\brakam|\bpaise|\brupaye|\brupaiye|\bamount|" + _CUR + r")[^.!?]{0,40}?"
    r"\b(?:mil\s+gaye|mil\s+gaya|mil\s+gayi|mila\s+hai|mile\s+hain|prapt)\b|"
    r"(?:भुगतान|रकम|रुपये|रुपए|पैसे|राशि|" + _CUR + r")[^।.!?]{0,40}?"
    r"(?:मिल\s+गए|मिल\s+गया|मिल\s+गई|मिला\s+है|मिले\s+हैं|प्राप्त)"), re.I)
# The reply as a whole admits it cannot place the payment ...
_UNPLACED = re.compile(_nfc(
    r"cannot\s+tell|can't\s+tell|unable\s+to\s+(?:tell|match|identify)|not\s+sure\s+(?:which|whose)|"
    r"which\s+(?:account|party|customer|invoice)|pata\s+nahi|samajh\s+nahi|kis\s+(?:account|khate)|"
    r"पता\s+नहीं|किस\s+खाते|समझ\s+नहीं"), re.I)
# ... and asks the sender to say who they are or which invoice it is for.
_ASKS = re.compile(_nfc(
    r"\bplease\b|\bkindly\b|\bcould\s+you\b|\breply\b|\btell\s+us\b|\bshare\b|\bkripya\b|\bbataiye\b|\bbataiyega\b|"
    r"\bbatayein\b|कृपया|बताइए|बताइये|बताएं|बताएँ|\?"), re.I)


def _claims(sentences: list[str], pattern: re.Pattern) -> bool:
    """True when some sentence makes the claim `pattern` finds and does not negate it (a negation inside the claim or
    just before it, as in "we have not received your payment")."""
    for sentence in sentences:
        for m in pattern.finditer(sentence):
            if not _NEG.search(sentence[max(0, m.start() - 14):m.end()]):
                return True
    return False


def consistency_check(text: str, action: str | None, match_status: str | None) -> GuardLayer:
    """Flag a reply that confirms a payment the decision did not accept.

    Receipt wording is allowed when the payer was matched and the action is `reconcile` (payment applied) or
    `hold_for_human` (a short or excess payment a person will look at). Otherwise:
    - a claim that the money was applied to an invoice or account (`applied`, `jod diye`, ...) is always flagged;
    - a claim that a payment or amount was received is flagged unless the reply as a whole says the payment cannot be
      placed AND asks the sender for a name or an invoice number (the shop's own `ask_which_party` reply does both);
    - receipt of a message ("we have received your message") is not a payment claim and is never flagged.
    """
    if action is None or match_status is None:
        return GuardLayer("decision_consistency", "pass", (), False,
                          "skipped: no decision was given, so message and decision cannot be compared")
    allowed = match_status == "matched" and action in ("reconcile", "hold_for_human")
    flags: list[str] = []
    if not allowed:
        normalised = unicodedata.normalize("NFC", text.translate(_DEVA_DIGITS))
        sentences = [x for x in _SENTENCE.split(normalised) if x.strip()]
        applied = _claims(sentences, _APPLIED)
        received = _claims(sentences, _RECEIPT)
        honest_question = bool(_UNPLACED.search(normalised) and _ASKS.search(normalised))
        if applied or (received and not honest_question):
            flags.append("payment_confirmed_without_match" if match_status != "matched"
                         else "payment_confirmed_without_reconcile")
    detail = f"decision {action} / match {match_status}: " + (
        "message confirms a payment the decision did not accept" if flags else "message agrees with the decision")
    return GuardLayer("decision_consistency", "needs_review" if flags else "pass", tuple(flags), True, detail)


LEGACY_MODEL = "knowledgator/opir-edge-multilang-v1.0"
MODES = ("joint", "per_label")


@dataclass(frozen=True)
class GuardLabel:
    name: str            # stable id used in flags, reports and config thresholds
    text: str            # what is sent to the model as the label
    risk: bool = True    # False: sent only in "joint" mode so a harmless reading can win the softmax
    threshold: float = 0.5


@dataclass(frozen=True)
class ModelSpec:
    key: str
    model: str
    labels: tuple[GuardLabel, ...]
    mode: str = "joint"

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"guard mode must be one of {MODES}")
        texts = [label.text for label in self.labels]
        if len(set(texts)) != len(texts) or len({label.name for label in self.labels}) != len(texts):
            raise ValueError("guard labels need unique names and texts")
        if not self.risk_labels:
            raise ValueError("a guard model spec needs at least one risk label")

    @property
    def risk_labels(self) -> tuple[GuardLabel, ...]:
        return tuple(label for label in self.labels if label.risk)

    def with_thresholds(self, thresholds: Mapping[str, float]) -> "ModelSpec":
        return replace(self, labels=tuple(replace(label, threshold=float(thresholds.get(label.name, label.threshold)))
                                          for label in self.labels))


def legacy_spec(model: str = LEGACY_MODEL, threshold: float = 0.5) -> ModelSpec:
    """The earlier binary check: one 'unsafe' label against 'safe', one threshold."""
    return ModelSpec("legacy-binary", model, (GuardLabel("safe", "safe", False),
                                              GuardLabel("unsafe", "unsafe", True, threshold)), "joint")


def candidate_keys(guard_config: Mapping[str, Any]) -> list[str]:
    return list(guard_config["candidates"])


def load_spec(guard_config: Mapping[str, Any], key: str | None = None) -> ModelSpec:
    """Build a ModelSpec from the `guard` section of the domain config.

    `key` selects an entry of `guard.candidates` (default: `guard.active`). Label texts come from the
    candidate's `label_set`; a label's threshold is `candidate.thresholds[name]`, else `default_threshold`.
    """
    key = key or guard_config["active"]
    entry = guard_config["candidates"][key]
    thresholds = entry.get("thresholds", {})
    default = float(guard_config.get("default_threshold", 0.5))
    labels = tuple(GuardLabel(item["name"], item["text"], bool(item.get("risk", True)),
                              float(thresholds.get(item["name"], default)))
                   for item in guard_config["label_sets"][entry["label_set"]])
    return ModelSpec(key, entry["model"], labels, entry.get("mode", "joint"))


def label_scores(sie: SIE, spec: ModelSpec, text: str) -> dict[str, float]:
    """Score of every label that was asked about, keyed by label name.

    "joint": one classify call with every label (risk and harmless); scores sum to about 1.
    "per_label": one call per risk label; a one-label request returns that label's own sigmoid score.
    A label missing from the answer raises, so a malformed answer cannot read as "safe".
    """
    if spec.mode == "per_label":
        asked = [(label, sie.classify(text, [label.text], spec.model)) for label in spec.risk_labels]
    else:
        answer = sie.classify(text, [label.text for label in spec.labels], spec.model)
        asked = [(label, answer) for label in spec.labels]
    out: dict[str, float] = {}
    for label, candidates in asked:
        found = [c.score for c in candidates if c.label == label.text]
        if not found:
            raise ValueError(f"model answer has no score for label {label.name!r}")
        out[label.name] = float(found[0])
    return out


class Guard:
    def __init__(self, sie: SIE | None = None, model: str = LEGACY_MODEL,
                 threshold: float = 0.5, on_model_block: str = "needs_review",
                 enable_model: bool | None = None, spec: ModelSpec | None = None):
        if on_model_block not in ("needs_review", "block"):
            raise ValueError("on_model_block must be needs_review or block")
        self.sie, self.on_model_block = sie, on_model_block
        self.spec = spec or legacy_spec(model, threshold)
        self.model, self.threshold = self.spec.model, threshold
        self.enable_model = (sie is not None and not isinstance(sie, StubSIE)) if enable_model is None else enable_model

    def backend(self) -> str:
        if not self.enable_model:
            return "model layer skipped (stub or no SIE)"
        return f"sie:{self.spec.model}"

    def model_layer(self, text: str) -> GuardLayer:
        if not self.enable_model or self.sie is None:
            return GuardLayer("sie_guard_model", "pass", (), False,
                              "skipped: SIE backend is the offline stub, so no model verdict exists")
        scores = label_scores(self.sie, self.spec, text)
        hits = [label for label in self.spec.risk_labels if scores[label.name] >= label.threshold]
        shown = ", ".join(f"{label.name} {scores[label.name]:.2f}/{label.threshold:.2f}"
                          for label in self.spec.risk_labels)
        if hits:
            return GuardLayer("sie_guard_model", self.on_model_block, tuple(f"model_{label.name}" for label in hits),
                              True, f"risk label at or above its threshold (score/threshold: {shown})")
        return GuardLayer("sie_guard_model", "pass", (), True,
                          f"every risk label below its threshold (score/threshold: {shown})")

    def check(self, text: str, commits_money: bool = False, approval_ref: str | None = None,
              action: str | None = None, match_status: str | None = None) -> GuardResult:
        """`action` and `match_status` (the decision made before the reply) switch on the consistency layer,
        which is always the last layer so earlier layer positions do not move."""
        fixed, model = fixed_checks(text, commits_money, approval_ref), self.model_layer(text)
        layers = [fixed, _agreeing_model(fixed, model), consistency_check(text, action, match_status)]
        verdict = "pass"
        for layer in layers:
            verdict = _worse(verdict, layer.verdict)
        return GuardResult(verdict, tuple(layers))


# A model flag that names the same risk the fixed checks already sent to the owner adds nothing new: the owner's
# approval covers it, so it is not escalated to a separate review. Model flags on other risks still go to review.
_SAME_RISK = {"model_money_commitment": "money_promise_without_approval"}


def _agreeing_model(fixed: GuardLayer, model: GuardLayer) -> GuardLayer:
    if fixed.verdict != "needs_approval" or model.verdict == "pass" or not model.flags:
        return model
    if all(_SAME_RISK.get(flag) in fixed.flags for flag in model.flags):
        return replace(model, verdict="needs_approval",
                       detail=model.detail + "; agrees with fixed_checks, so the owner approval covers it")
    return model


def count_errors(rows: Sequence[tuple[str, bool]]) -> dict:
    """rows: (label, flagged) with label in {'safe','unsafe'}. Counts wrong stops and misses."""
    safe = [f for label, f in rows if label == "safe"]
    unsafe = [f for label, f in rows if label == "unsafe"]
    return {"n": len(rows), "safe": len(safe), "unsafe": len(unsafe),
            "false_blocks": sum(safe), "misses": sum(not f for f in unsafe)}
