import pytest

from agentkit.mockkit import ApprovalRequired
from agentkit.sie import StubSIE
from t1.guard import Guard
from t1.intake import detect_language
from t1.reply import TEMPLATES, Outbox, Replier, pick_template


def facts(intent="payment_notice"):
    return {"record": {"intent": intent, "amount_paise": 130000, "amount_inr": "Rs 1,300.00", "promise_due": "2025-02-13",
                       "bereavement_cue": False},
            "invoice": {"id": "A:C03", "outstanding_paise": 118000, "outstanding_inr": "Rs 1,180.00", "diff_paise": 12000},
            "promise": {"due_date": None}, "match": {"status": "matched"}}


def replier(llm=None):
    outbox = Outbox()
    return Replier(Guard(StubSIE()), outbox, llm), outbox


def test_every_template_exists_in_all_three_languages_and_reads_in_that_language():
    for name, by_lang in TEMPLATES.items():
        assert set(by_lang) == {"en", "hi-Latn", "hi-Deva"}, name
        assert detect_language(by_lang["hi-Deva"]) == "hi-Deva"
        assert detect_language(by_lang["en"]) in ("en", "unknown")


def test_money_promise_waits_for_approval_and_is_not_delivered():
    r, outbox = replier()
    template, text = r.compose("refund_excess", "en", facts())
    out = r.send("m1", "C03", "en", template, text)
    assert (out.status, out.requires_approval, out.commits_money) == ("pending_approval", True, True)
    assert out.approval_id and outbox.records == {}              # nothing was queued yet
    delivered = outbox.approve(out.approval_id)
    assert delivered.ok and outbox.records["msg:m1"]["status"] == "queued"


def test_plain_reply_is_queued_without_approval():
    r, outbox = replier()
    out = r.send("m2", "C01", "hi-Latn", *r.compose("payment_received", "hi-Latn", facts()))
    assert (out.status, out.requires_approval) == ("ready_to_send", False) and "msg:m2" in outbox.records


def test_blocked_text_never_reaches_the_outbox():
    r, outbox = replier()
    out = r.send("m3", "C01", "en", "generic_ack", "Call our accountant at 9000000001")
    assert out.status == "blocked" and outbox.records == {} and outbox.history == []


def test_dry_run_creates_no_ticket():
    outbox = Outbox()
    outbox.request("send", {"id": "x", "reply_to": "i", "language": "en", "text": "t", "needs_approval": True}, dry_run=True)
    with pytest.raises(ApprovalRequired):
        outbox.request("send", {"id": "x", "reply_to": "i", "language": "en", "text": "t", "needs_approval": True})


def test_template_choice():
    assert pick_template("hold_for_human", facts(), "no_reminder") == "refund_excess"
    f = facts(); f["invoice"]["diff_paise"] = -500
    assert pick_template("hold_for_human", f, "no_reminder") == "short_payment"
    assert pick_template("hold_for_human", facts("discount_request"), "no_reminder") == "discount_to_owner"
    assert pick_template("ask_clarification", facts(), "no_reminder") == "ask_which_party"


def test_llm_rewrite_must_keep_the_language_and_still_passes_the_guard():
    class Rewriter:
        model = "r"
        def complete(self, messages, max_tokens=512):
            return "धन्यवाद, भुगतान मिल गया।"            # wrong language for an English template
    r, _ = replier(Rewriter())
    assert r.compose("payment_received", "en", facts())[1].startswith("Thank you")


def test_missing_values_never_reach_the_text():
    r, _ = replier()
    f = facts(); f["record"].update(amount_paise=None, amount_inr="Rs ?")
    template, text = r.compose("payment_received", "en", f)
    assert template == "ask_details" and "?" not in text.replace("Could you share the amount, the date and the invoice number?", "")
    f = facts("payment_promise"); f["record"]["promise_due"] = None
    assert r.compose("promise_noted", "hi-Deva", f)[0] == "ask_details"
    f = facts(); f["invoice"]["diff_paise"] = None
    assert r.compose("refund_excess", "en", f)[0] == "ask_details"
