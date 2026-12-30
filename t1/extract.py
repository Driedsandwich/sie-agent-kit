"""Structured extraction: fixed-form readers first, SIE span extraction second, a large LLM last.

The fixed-form readers understand rupee amounts (₹, Rs, INR, "/-", lakh, crore, Indian digit
grouping 1,50,000, Devanagari digits), quantities with units, dates and weekday words, and a few
payer-name patterns. Confidence is a completeness score over the fields found; it is a heuristic
and is NOT calibrated against ground truth.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping

from agentkit.cascade import EscalationPolicy, TierResult, run_cascade
from agentkit.evidence import Evidence, Locator
from agentkit.sie import SIE, StubSIE
from agentkit.trace import TraceSink, json_value

from .schema import ExtractedRecord

_DEVA_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUM = r"\d[\d,]*(?:\.\d+)?"
_MULT = {"lakh": 10**5, "lakhs": 10**5, "lac": 10**5, "lacs": 10**5, "लाख": 10**5,
         "crore": 10**7, "crores": 10**7, "करोड़": 10**7, "करोड": 10**7,
         "hazaar": 10**3, "hazar": 10**3, "thousand": 10**3, "हज़ार": 10**3, "हजार": 10**3, "k": 10**3}
_MULT_RE = "|".join(sorted((re.escape(k) for k in _MULT), key=len, reverse=True))
_CUR = r"(?:₹|Rs\.?|INR|रु\.?|रू\.?)"
# Spoken-form spellings vary with each voice note (Whisper wrote "Rupe", "Rupay", "रुप्य", "रुपिय" for the same word), so the
# rupee word is matched by its stem, not by a list of spellings (held-out voice notes, 2026-12-02).
_RUPEE_WORD = r"(?:rup[aeiy]+s?\b|rs\b|र[ुू]प[\u0900-\u097F]*)"
_AMOUNT_PATTERNS = (
    re.compile(rf"{_CUR}\s*(?P<n>{_NUM})(?:\s*(?P<m>{_MULT_RE})\b)?", re.I),
    re.compile(rf"(?<![\w/.,]){'(?P<n>' + _NUM + ')'}\s*(?P<m>{_MULT_RE})\b(?:\s*{_RUPEE_WORD})?", re.I),
    re.compile(rf"(?<![\w/.,])(?P<n>{_NUM})\s*(?:/-|{_RUPEE_WORD})", re.I),
)
# English number words before a rupee word ("thirty-two hundred rupees", "seven thousand four hundred and fifty rupees")
_WORD_VALUES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
_WORD_VALUES.update({w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())})
_WORD_SCALES = {"hundred": 100, "thousand": 10**3, "lakh": 10**5, "lakhs": 10**5, "crore": 10**7, "crores": 10**7}
_NUMWORD = "|".join(sorted((*_WORD_VALUES, *_WORD_SCALES), key=len, reverse=True))
_WORD_AMOUNT = re.compile(rf"\b(?P<w>(?:{_NUMWORD})(?:(?:[\s-]+|\s+and\s+)(?:{_NUMWORD}))*)\s+{_RUPEE_WORD}", re.I)


def words_to_number(words: str) -> int | None:
    total, current, seen = 0, 0, False
    for w in re.split(r"[\s-]+", words.lower()):
        if w == "and" or not w:
            continue
        if w in _WORD_VALUES:
            current += _WORD_VALUES[w]
        elif w == "hundred":
            current = (current or 1) * 100
        elif w in _WORD_SCALES:
            total += (current or 1) * _WORD_SCALES[w]
            current = 0
        else:
            return None
        seen = True
    return total + current if seen else None


_UNITS = {"kg": "kg", "kgs": "kg", "kilo": "kg", "kilos": "kg", "किलो": "kg", "box": "box", "boxes": "box",
          "डिब्बे": "box", "pcs": "piece", "pc": "piece", "piece": "piece", "pieces": "piece", "पीस": "piece",
          "bag": "bag", "bags": "bag"}
_QTY_RE = re.compile(rf"(?<![\w.,₹])(?P<n>\d+(?:\.\d+)?)\s*(?P<u>{'|'.join(map(re.escape, _UNITS))})(?!\w)", re.I)

_WEEKDAYS = {"monday": 0, "somvar": 0, "सोमवार": 0, "tuesday": 1, "mangalvar": 1, "मंगलवार": 1,
             "wednesday": 2, "budhvar": 2, "बुधवार": 2, "thursday": 3, "guruvar": 3, "veervar": 3, "गुरुवार": 3,
             "friday": 4, "shukravar": 4, "शुक्रवार": 4, "saturday": 5, "shanivar": 5, "शनिवार": 5,
             "sunday": 6, "ravivar": 6, "रविवार": 6}
_MONTHS = {m: i + 1 for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split())}

_PROMISE = re.compile(r"\b(dunga|dungi|denge|bhejunga|bhej\s+dunga|karunga|will\s+pay|will\s+send|"
                      r"by\s+tomorrow|kal\s+tak)\b|दूँगा|दूंगा|दूँगी|देंगे|भेज\s+दूँगा|कल\s+तक", re.I)
_PAST_PAYMENT = re.compile(r"\b(sent|paid|credited|received|bheja|bhej\s+diya|payment\s+successful|"
                           r"transferred)\b|UPI/|NEFT|IMPS|RTGS|भुगतान\s+सफल|भेज\s+दिया|भेजा|CREDIT", re.I)
_DISCOUNT = re.compile(r"\b(discount|rebate|concession|chhoot|chhut|chut)\b|छूट", re.I)
_HOLD = re.compile(r"\b(please\s+wait|few\s+days|thoda\s+waqt|ruk\s+jao|kuch\s+din)\b|इंतज़ार|इंतजार", re.I)
_BEREAVEMENT = re.compile(r"\b(shok|dehant|nidhan|passed\s+away|bereavement|death\s+in)\b|शोक|देहांत|निधन", re.I)
_PAYER_LABEL = (r"(?:\b(?:received\s+from|paid\s+by|from|sender|payer|remitter)\b|"
                r"भेजने\s+वाला|प्रेषक|भुगतानकर्ता|से\s+प्राप्त)")
_NAME_STOP = r"(?=\s*(?:[,;/|\n]|\d|०|₹|Rs\b|INR\b|ref\b|utr\b|UPI\b|\bon\b|\bfor\b|$))"
_PAYER_PATTERNS = (
    re.compile(r"UPI/(?:CR/)?\d+/(?P<n>[^/\n]+)/", re.I),
    re.compile(r"(?:NEFT|IMPS|RTGS)[-/][A-Z0-9]+[-/](?P<n>[^-/\n]+?)(?:[-/]|$)", re.I | re.M),
    re.compile(rf"{_PAYER_LABEL}\s*[:\-]?\s*(?P<n>[A-Za-z][A-Za-z&.' ]{{2,50}}?){_NAME_STOP}", re.I),
    re.compile(rf"{_PAYER_LABEL}\s*[:\-]?\s*(?P<n>[ऀ-ॿ][ऀ-ॿ ]{{1,40}}?){_NAME_STOP}"),
    re.compile(r"(?:main|mai|mein|hum|this\s+is)\s+(?P<n>[A-Za-z][A-Za-z ]{2,40}?)\s+(?:se|from)\s+(?:bol|baat|speaking)", re.I),
    re.compile(r"(?P<n>[A-Za-z][A-Za-z ]{2,40}?)\s+(?:se|ki\s+taraf\s+se)\s+(?:bol|baat)", re.I),
    re.compile(r"(?P<n>[ऀ-ॿ][ऀ-ॿ ]{1,40}?)\s+से\s+(?:बोल|बात)"),
)
_LABELS = ["party name", "amount", "date", "reference number", "product", "quantity"]


@dataclass(frozen=True)
class AmountHit:
    paise: int
    start: int
    end: int
    text: str


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S | re.I)


def parse_json_object(reply: str) -> dict:
    """The first JSON object in an LLM reply. Chat models often wrap JSON in a ```json fence; a reply that is not an
    object gives {} (the tier then adds nothing)."""
    text = reply or ""
    m = _FENCE_RE.match(text)
    if m:
        text = m.group(1)
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        try:
            data = json.loads(text[start:end + 1]) if 0 <= start < end else {}
        except ValueError:
            data = {}
    return data if isinstance(data, dict) else {}


# Speech recognition glues Hinglish function words onto neighbours ("se bol raha" -> "Sibal Raha", "kal tak" ->
# "Kaltak"; Whisper large-v3-turbo, 2026-12-02). Split them back only in these contexts so names such as Sibal stay.
_ASR_GLUE = (
    (re.compile(r"\b(?:sibal|sebol|sibol|sebal)(?=\s+rah[aei]\b)", re.I), "se bol"),
    (re.compile(r"\bkaltak\b", re.I), "kal tak"),
    (re.compile(r"\bparsontak\b", re.I), "parson tak"),
)


def unglue_asr(text: str) -> str:
    for pattern, repl in _ASR_GLUE:
        text = pattern.sub(repl, text)
    return text


def normalise_digits(text: str) -> str:
    return text.translate(_DEVA_DIGITS)


def _to_paise(number: str, multiplier: int = 1) -> int:
    value = Decimal(number.replace(",", "")) * multiplier * 100
    return int(value.to_integral_value(ROUND_HALF_UP))


def parse_amounts(text: str) -> list[AmountHit]:
    """Rupee amounts as integer paise, leftmost-longest, without double counting overlaps."""
    text = normalise_digits(text)
    hits: list[AmountHit] = []
    for pattern in _AMOUNT_PATTERNS:
        for m in pattern.finditer(text):
            mult = _MULT.get((m.groupdict().get("m") or "").lower(), 1)
            try:
                paise = _to_paise(m.group("n"), mult)
            except Exception:
                continue
            hits.append(AmountHit(paise, m.start(), m.end(), m.group(0).strip()))
    for m in _WORD_AMOUNT.finditer(text):
        value = words_to_number(m.group("w"))
        if value:
            hits.append(AmountHit(value * 100, m.start(), m.end(), m.group(0).strip()))
    hits.sort(key=lambda h: (h.start, -(h.end - h.start)))
    result: list[AmountHit] = []
    for hit in hits:
        if result and hit.start < result[-1].end:
            continue
        result.append(hit)
    return result


def parse_quantities(text: str) -> list[dict]:
    text = normalise_digits(text)
    amount_spans = [(h.start, h.end) for h in parse_amounts(text)]
    out = []
    for m in _QTY_RE.finditer(text):
        if any(s <= m.start() < e for s, e in amount_spans):
            continue
        out.append({"quantity": m.group("n"), "unit": _UNITS[m.group("u").lower()], "text": m.group(0)})
    return out


def _valid_iso_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def parse_dates(text: str, today: date) -> list[tuple[str, str, int, int]]:
    """Return (iso_date, kind, start, end). Relative words resolve against `today` (the world clock)."""
    text = normalise_digits(text)
    found: list[tuple[str, str, int, int]] = []
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
        if _valid_iso_date(m.group(0)):
            found.append((m.group(0), "explicit", m.start(), m.end()))
    for m in re.finditer(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", text):
        try:
            found.append((date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat(),
                          "explicit", m.start(), m.end()))
        except ValueError:
            pass
    for m in re.finditer(r"\b(\d{1,2})\s+([A-Za-z]{3})[a-z]*\s+(\d{4})\b", text):
        month = _MONTHS.get(m.group(2).lower())
        if month:
            try:
                found.append((date(int(m.group(3)), month, int(m.group(1))).isoformat(),
                              "explicit", m.start(), m.end()))
            except ValueError:
                pass
    for m in re.finditer(r"\b(tomorrow|kal)\b|कल", text, re.I):
        found.append(((today + timedelta(days=1)).isoformat(), "relative", m.start(), m.end()))
    for m in re.finditer(r"\b(parso|day after tomorrow)\b|परसों", text, re.I):
        found.append(((today + timedelta(days=2)).isoformat(), "relative", m.start(), m.end()))
    for m in re.finditer(r"\b(today|aaj)\b|आज", text, re.I):
        found.append((today.isoformat(), "relative", m.start(), m.end()))
    for word, weekday in _WEEKDAYS.items():
        for m in re.finditer(rf"\b{word}\b" if word.isascii() else word, text, re.I):
            delta = (weekday - today.weekday()) % 7 or 7
            found.append(((today + timedelta(days=delta)).isoformat(), "weekday", m.start(), m.end()))
    return sorted(found, key=lambda x: x[2])


def _payer(text: str) -> tuple[str, int, int] | None:
    for pattern in _PAYER_PATTERNS:
        m = pattern.search(text)
        if m:
            name = re.sub(r"\s+", " ", m.group("n")).strip(" -_.")
            if len(name) >= 2:
                return name, m.start("n"), m.end("n")
    return None


def _intent(text: str) -> tuple[str, list[str]]:
    cues = ["bereavement"] if _BEREAVEMENT.search(text) else []
    promise, past = bool(_PROMISE.search(text)), bool(_PAST_PAYMENT.search(text))
    if _DISCOUNT.search(text):
        return "discount_request", cues
    if cues or _HOLD.search(text):
        return "hold_request", cues
    if promise and not past:
        return "payment_promise", cues
    if past:
        return "payment_notice", cues
    if promise:
        return "payment_promise", cues
    return "other", cues


def completeness(fields: Mapping[str, Any]) -> float:
    """Heuristic completeness over the fields an intent needs (uncalibrated)."""
    intent = fields.get("intent", "other")
    has = lambda k: fields.get(k) not in (None, "", ())
    if intent == "payment_notice":
        score = 0.2 + 0.4 * has("amount_paise") + (0.3 if has("payer_name") else 0.15 * has("reference"))
        score += 0.1 * (has("reference") or has("date"))
    elif intent == "payment_promise":
        score = 0.2 + 0.3 * has("amount_paise") + 0.3 * has("promise_due") + 0.2 * has("payer_name")
    elif intent == "discount_request":
        score = 0.4 + 0.3 * has("amount_paise") + 0.3 * has("payer_name")
    elif intent == "hold_request":
        score = 0.5 + 0.2 * has("cues") + 0.3 * has("payer_name")
    else:
        score = 0.3
    return round(min(1.0, score), 3)


def read_fixed_forms(text: str, today: date) -> dict[str, Any]:
    """Tier 0: deterministic readers. Returns raw fields plus spans for evidence (offsets into `text`).

    Speech-recognition glue ("Sibal Raha", "Kaltak") is split first; spans found in the split text are moved back to
    the same words in the original, and a span whose words only exist after the split is dropped (the value stays)."""
    fixed = unglue_asr(text)
    fields = _read_fixed_forms(fixed, today)
    if fixed != text:
        spans = {}
        for key, (start, end, value) in fields["spans"].items():
            at = text.find(fixed[start:end])
            if at >= 0:
                spans[key] = (at, at + (end - start), value)
        fields["spans"] = spans
    return fields


def _read_fixed_forms(text: str, today: date) -> dict[str, Any]:
    amounts = parse_amounts(text)
    intent, cues = _intent(text)
    fields: dict[str, Any] = {"intent": intent, "cues": tuple(cues), "spans": {}}
    if amounts:
        fields["amount_paise"] = amounts[0].paise
        fields["spans"]["amount_paise"] = (amounts[0].start, amounts[0].end, amounts[0].text)
    payer = _payer(text)
    if payer:
        fields["payer_name"] = payer[0]
        fields["spans"]["payer_name"] = (payer[1], payer[2], payer[0])
    refs = re.findall(r"(?<!\d)\d{9,16}(?!\d)", normalise_digits(text))   # "UTR318276..." has no word boundary
    if refs:
        fields["reference"] = refs[0]
    dates = parse_dates(text, today)
    if dates:
        iso, kind, s, e = dates[0]
        if intent == "payment_promise":
            fields["promise_due"] = iso
        else:
            fields["date"] = iso
        fields["spans"]["promise_due" if intent == "payment_promise" else "date"] = (s, e, iso)
    quantities = parse_quantities(text)
    if quantities:
        fields["quantities"] = tuple(quantities)
    return fields


class _State:
    """Fields accumulated across tiers for one input."""

    def __init__(self, text: str, today: date, item_id: str):
        self.text, self.today, self.item_id = text, today, item_id
        self.fields: dict[str, Any] = {}
        self.sources: dict[str, tuple[str, str]] = {}   # field -> (extracted_by, status)
        self.tiers: list[str] = []

    def merge(self, new: Mapping[str, Any], by: str, status: str, overwrite: bool = False) -> None:
        for key, value in new.items():
            if key == "spans" or value in (None, "", ()):
                continue
            if overwrite or self.fields.get(key) in (None, "", ()):
                self.fields[key] = value
                self.sources[key] = (by, status)
        if "spans" in new:
            current = self.fields.setdefault("spans", {})
            for key, value in new["spans"].items():
                current.setdefault(key, value)

    def label(self) -> str:
        return json.dumps({k: v for k, v in self.fields.items() if k != "spans"},
                          sort_keys=True, ensure_ascii=False, default=str)


class _RuleTier:
    name, kind = "fixed_form_readers", "rule"

    def __init__(self, state: _State):
        self.state = state

    def decide(self, task: str, payload: Mapping[str, Any]) -> TierResult:
        s = self.state
        s.merge(read_fixed_forms(s.text, s.today), "fixed_form_readers", "confirmed")
        s.tiers.append(self.name)
        return TierResult(s.label(), completeness(s.fields), model=None)


class _SieTier:
    kind = "small_model"

    def __init__(self, state: _State, sie: SIE, model: str, threshold: float):
        self.state, self.sie, self.model, self.threshold = state, sie, model, threshold
        self.name = f"sie_extract:{model}"

    def decide(self, task: str, payload: Mapping[str, Any]) -> TierResult:
        s = self.state
        spans = [e for e in self.sie.extract(s.text, _LABELS, self.model)
                 if float(e.get("score", 0)) >= self.threshold]
        found: dict[str, Any] = {}
        for entity in sorted(spans, key=lambda e: -float(e.get("score", 0))):
            label, span = entity.get("label"), str(entity.get("text", "")).strip()
            if label == "party name" and "payer_name" not in found and span:
                found["payer_name"] = span
            elif label == "amount" and "amount_paise" not in found:
                hits = parse_amounts(span) or parse_amounts("Rs " + span)
                if hits:
                    found["amount_paise"] = hits[0].paise
        s.merge(found, self.name, "inferred")
        s.tiers.append(self.name)
        return TierResult(s.label(), completeness(s.fields), model=self.model,
                          latency_ms=float(getattr(self.sie, "last_latency_ms", 0.0)))


class _LlmTier:
    kind = "large_model"

    def __init__(self, state: _State, llm: Any):
        self.state, self.llm = state, llm
        self.name = f"llm_extract:{getattr(llm, 'model', 'llm')}"

    def decide(self, task: str, payload: Mapping[str, Any]) -> TierResult:
        s = self.state
        known = {k: v for k, v in s.fields.items() if k != "spans"}
        reply = self.llm.complete([
            {"role": "system", "content": "Extract trade-message fields as one JSON object with keys "
             "intent, payer_name, amount_paise (integer), promise_due (ISO date), date, reference. "
             "Use null for anything not stated. Do not guess. The text may be a speech transcript: in "
             "Hinglish 'main <business> se bol raha hoon' names the speaker's business, which is the payer, and "
             "speech recognition can glue words together ('Sibal Raha' = 'se bol raha', 'Kaltak' = 'kal tak')."},
            {"role": "user", "content": json.dumps({"text": s.text, "today": s.today.isoformat(),
                                                    "already_known": known}, ensure_ascii=False, default=str)}])
        data = parse_json_object(reply)
        clean: dict[str, Any] = {}
        if isinstance(data, dict):
            if isinstance(data.get("payer_name"), str):
                clean["payer_name"] = data["payer_name"].strip()
            if type(data.get("amount_paise")) is int and data["amount_paise"] >= 0:
                clean["amount_paise"] = data["amount_paise"]
            for key in ("promise_due", "date"):
                if isinstance(data.get(key), str) and _valid_iso_date(data[key]):
                    clean[key] = data[key]
            if data.get("intent") in ("payment_notice", "payment_promise", "discount_request",
                                      "hold_request", "other") and s.fields.get("intent") == "other":
                clean["intent"] = data["intent"]
        s.merge(clean, self.name, "inferred")
        s.tiers.append(self.name)
        return TierResult(s.label(), min(completeness(s.fields), 0.95), model=getattr(self.llm, "model", None))


class Extractor:
    """Runs the extraction cascade for one input and emits trace events."""

    def __init__(self, sie: SIE | None = None, sie_model: str = "urchade/gliner_multi-v2.1",
                 llm: Any = None, min_confidence: float = 0.8, span_threshold: float = 0.5,
                 use_sie: bool | None = None):
        self.sie, self.sie_model, self.llm = sie, sie_model, llm
        self.use_sie = (sie is not None and not isinstance(sie, StubSIE)) if use_sie is None else use_sie
        self.policy = EscalationPolicy(min_confidence=min_confidence)
        self.span_threshold = span_threshold

    def extract(self, item_id: str, text: str, today: date, sink: TraceSink, run_id: str,
                step: int) -> tuple[ExtractedRecord, int]:
        state = _State(text, today, item_id)
        tiers: list[Any] = [_RuleTier(state)]
        if self.use_sie and self.sie is not None:
            tiers.append(_SieTier(state, self.sie, self.sie_model, self.span_threshold))
        if self.llm is not None:
            tiers.append(_LlmTier(state, self.llm))
        decision = run_cascade("extract_record", {"item_id": item_id}, tiers, self.policy, sink, run_id, step)
        step += len(decision.events)
        f = state.fields
        evidence = []
        for key in ("amount_paise", "payer_name", "date", "promise_due", "reference"):
            if f.get(key) is None:
                continue
            span = f.get("spans", {}).get(key)
            by, status = state.sources.get(key, ("fixed_form_readers", "confirmed"))
            evidence.append(json_value(Evidence(
                id=f"{item_id}:{key}", field=key, value=f[key],
                locator=Locator(source_id=item_id, char_start=span[0] if span else None,
                                char_end=span[1] if span else None),
                status=status, confidence=None, extracted_by=by)))
        record = ExtractedRecord(
            intent=f.get("intent", "other"), confidence=completeness(f), payer_name=f.get("payer_name"),
            amount_paise=f.get("amount_paise"), date=f.get("date"), promise_due=f.get("promise_due"),
            reference=f.get("reference"), quantities=tuple(f.get("quantities", ())),
            cues=tuple(f.get("cues", ())), evidence=tuple(evidence), tiers=tuple(state.tiers))
        return record, step
