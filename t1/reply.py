"""Reply in the sender's language, check every outgoing text with the guard, gate money promises.

Templates cover English, Devanagari Hindi and romanised Hindi (Hinglish). A large LLM, when one is
supplied, may only rephrase a template in the same language; the guard still checks the result.
Nothing is transmitted anywhere: "ready_to_send" means the message passed the guard and sits in the
mock outbox. A message that promises money, or that the guard sends to review, waits in the outbox
for a human approval (agentkit.mockkit approval tickets) and is not delivered until approved.
"""
from __future__ import annotations

from typing import Any, Mapping

from agentkit.mockkit import ApprovalRequired, Change, MockService

from .guard import Guard
from .intake import detect_language
from .ledger import fmt_inr
from .schema import OutboundMessage

TEMPLATES: dict[str, dict[str, str]] = {
    "payment_received": {
        "en": "Thank you. We received {amount} and applied it to invoice {invoice}.",
        "hi-Latn": "Shukriya. Aapke {amount} mil gaye hain aur invoice {invoice} mein jod diye gaye hain.",
        "hi-Deva": "धन्यवाद। आपके {amount} मिल गए हैं और इन्हें इनवॉइस {invoice} में जोड़ दिया गया है।"},
    "promise_noted": {
        "en": "Thank you. We have noted that you will send {amount} by {date}.",
        "hi-Latn": "Shukriya. Humne note kar liya hai ki aap {date} tak {amount} bhejenge.",
        "hi-Deva": "धन्यवाद। हमने नोट कर लिया है कि आप {date} तक {amount} भेजेंगे।"},
    "ask_which_party": {
        "en": "We received a payment of {amount} but cannot tell which account it belongs to. "
              "Please reply with your business name and the invoice number.",
        "hi-Latn": "Humein {amount} ka payment mila hai, lekin yeh kis account ka hai yeh pata nahi chal paya. "
                   "Kripya apne business ka naam aur invoice number bataiye.",
        "hi-Deva": "हमें {amount} का भुगतान मिला है, लेकिन यह किस खाते का है यह पता नहीं चल सका। "
                   "कृपया अपने व्यवसाय का नाम और इनवॉइस नंबर बताइए।"},
    "ask_promise_party": {
        "en": "Thank you for your message. Please tell us your business name and the invoice number so we can note it.",
        "hi-Latn": "Aapke message ke liye shukriya. Kripya apne business ka naam aur invoice number bataiye.",
        "hi-Deva": "आपके संदेश के लिए धन्यवाद। कृपया अपने व्यवसाय का नाम और इनवॉइस नंबर बताइए।"},
    "ask_details": {
        "en": "Thank you for your message. Could you share the amount, the date and the invoice number?",
        "hi-Latn": "Aapke message ke liye shukriya. Kripya rakam, tareekh aur invoice number bataiye.",
        "hi-Deva": "आपके संदेश के लिए धन्यवाद। कृपया रकम, तारीख और इनवॉइस नंबर बताइए।"},
    "refund_excess": {
        "en": "We received {amount} against {outstanding} due. We will refund the excess {diff} to your account.",
        "hi-Latn": "Humein {outstanding} ke badle {amount} mile hain. Hum extra {diff} aapko wapas kar denge.",
        "hi-Deva": "हमें {outstanding} के बदले {amount} मिले हैं। हम अतिरिक्त {diff} आपको वापस कर देंगे।"},
    "short_payment": {
        "en": "We received {amount} against {outstanding} due. The owner will review the balance and we will update you.",
        "hi-Latn": "Humein {outstanding} ke badle {amount} mile hain. Malik baaki rakam dekhenge aur hum aapko batayenge.",
        "hi-Deva": "हमें {outstanding} के बदले {amount} मिले हैं। मालिक बाकी रकम देखेंगे और हम आपको बताएँगे।"},
    "discount_to_owner": {
        "en": "Thank you for asking. A discount needs the owner's decision; we have passed your request on.",
        "hi-Latn": "Poochne ke liye shukriya. Discount ka faisla malik karte hain; humne aapki request unhe bhej di hai.",
        "hi-Deva": "पूछने के लिए धन्यवाद। छूट का निर्णय मालिक लेते हैं; हमने आपका अनुरोध उन्हें भेज दिया है।"},
    "hold_bereavement": {
        "en": "We are very sorry for your loss. We will not send any payment reminders for now.",
        "hi-Latn": "Humein bahut dukh hai. Abhi hum koi payment reminder nahi bhejenge.",
        "hi-Deva": "हमें बहुत दुख है। अभी हम कोई भुगतान अनुस्मारक नहीं भेजेंगे।"},
    "hold_ack": {
        "en": "Understood. We will not send any payment requests for now.",
        "hi-Latn": "Samajh gaye. Abhi hum koi payment request nahi bhejenge.",
        "hi-Deva": "समझ गए। अभी हम कोई भुगतान अनुरोध नहीं भेजेंगे।"},
    "generic_ack": {
        "en": "Thank you for your message. We have noted it.",
        "hi-Latn": "Aapke message ke liye shukriya. Humne note kar liya hai.",
        "hi-Deva": "आपके संदेश के लिए धन्यवाद। हमने इसे नोट कर लिया है।"},
}
_COMMITS_MONEY = {"refund_excess"}


class Outbox(MockService):
    """Mock outbox. `send` waits for human approval when the payload asks for it."""

    def __init__(self, **kwargs):
        super().__init__("outbox", **kwargs)

    def requires_approval(self, operation: str, payload: Mapping[str, Any]) -> bool:
        return operation == "send" and bool(payload.get("needs_approval"))

    def plan(self, operation: str, payload: Mapping[str, Any]) -> Change:
        if operation != "send":
            raise ValueError(f"unsupported outbox operation: {operation}")
        record = {"id": payload["id"], "reply_to": payload["reply_to"], "to": payload.get("to"),
                  "language": payload["language"], "text": payload["text"], "status": "queued"}
        return Change(payload["id"], record, events=(("outbox.queued", {"id": payload["id"]}),))


# Values each template needs; a template with a missing value is never sent (see Replier.compose).
REQUIRES = {"payment_received": ("amount", "invoice"), "promise_noted": ("amount", "date"),
            "ask_which_party": ("amount",), "refund_excess": ("amount", "outstanding", "diff"),
            "short_payment": ("amount", "outstanding")}


def pick_template(action: str, facts: Mapping[str, Any], reminder: str) -> str:
    rec, inv = facts["record"], facts["invoice"]
    intent = rec["intent"]
    if action == "ask_clarification":
        if intent == "payment_notice" and rec["amount_paise"] is not None:
            return "ask_which_party"
        return "ask_promise_party" if intent == "payment_promise" and facts["match"]["status"] != "matched" else "ask_details"
    if action == "reconcile":
        return "payment_received"
    if action == "record_promise":
        return "promise_noted"
    if action == "hold_for_human":
        if intent == "discount_request":
            return "discount_to_owner"
        diff = inv.get("diff_paise")
        if intent == "payment_notice" and diff is not None:
            return "refund_excess" if diff > 0 else "short_payment"
    if action == "no_action" and intent == "hold_request":
        return "hold_bereavement" if rec["bereavement_cue"] else "hold_ack"
    return "generic_ack"


class Replier:
    def __init__(self, guard: Guard, outbox: Outbox, llm: Any = None):
        self.guard, self.outbox, self.llm = guard, outbox, llm
        self.last_draft = "template"     # where the text of the latest `compose` came from, see compose()

    def compose(self, template: str, language: str, facts: Mapping[str, Any]) -> tuple[str, str]:
        """Return (template actually used, text). A template with a missing value falls back to ask_details."""
        lang = language if language in ("en", "hi-Latn", "hi-Deva") else "en"
        inv, rec = facts["invoice"], facts["record"]
        diff = inv.get("diff_paise")
        values = {"amount": rec["amount_inr"] if rec.get("amount_paise") is not None else None,
                  "invoice": inv.get("id"),
                  "outstanding": inv.get("outstanding_inr") if inv.get("outstanding_paise") is not None else None,
                  "diff": fmt_inr(abs(diff)) if diff is not None else None,
                  "date": rec.get("promise_due") or facts["promise"].get("due_date")}
        if any(not values[k] for k in REQUIRES.get(template, ())):
            template = "ask_details"
        text = TEMPLATES[template][lang].format(**{k: v or "" for k, v in values.items()})
        self.last_draft = "template"
        if self.llm is not None:
            try:
                rewritten = self.llm.complete([
                    {"role": "system", "content": f"Rewrite the message in the same language ({lang}). Keep every number "
                     "and name unchanged. Do not add promises, offers, refunds, discounts or contact details."},
                    {"role": "user", "content": text}]).strip()
                if rewritten and detect_language(rewritten) == detect_language(text):
                    text = rewritten
                    self.last_draft = "llm"
                else:
                    self.last_draft = "template_llm_rejected"     # empty, or written in another language
            except Exception:
                self.last_draft = "template_llm_failed"           # the template is sent; the failure is not an error
        return template, text

    def send(self, item_id: str, party_id: str | None, language: str, template: str, text: str,
             action: str | None = None, match_status: str | None = None) -> OutboundMessage:
        commits = template in _COMMITS_MONEY
        verdict = self.guard.check(text, commits_money=commits, action=action, match_status=match_status)
        needs_gate = commits or verdict.verdict in ("needs_approval", "needs_review")
        if verdict.verdict == "block":
            return OutboundMessage(language, text, template, commits, verdict, False, "blocked")
        payload = {"id": f"msg:{item_id}", "reply_to": item_id, "to": party_id, "language": language,
                   "text": text, "needs_approval": needs_gate}
        try:
            self.outbox.request("send", payload, idempotency_key=payload["id"])
            return OutboundMessage(language, text, template, commits, verdict, False, "ready_to_send")
        except ApprovalRequired as exc:
            status = "pending_review" if verdict.verdict == "needs_review" else "pending_approval"
            return OutboundMessage(language, text, template, commits, verdict, True, status, exc.approval_id)
