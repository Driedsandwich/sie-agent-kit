"""Fixes for what the first real run (real SIE on CPU, Gemini as the LLM, 2026-12-02) showed."""
from datetime import date

from t1 import extract
from t1.guard import _agreeing_model, fixed_checks
from t1.schema import GuardLayer as SchemaLayer

TODAY = date(2025, 2, 12)
WHISPER = "Namaste Main Lantern Supply Sibal Raha Hoon, Kaltak 1180 Rupe Bej Dunga."


def test_fenced_json_from_a_chat_model_is_read():
    fenced = '```json\n{\n  "intent": "payment_promise",\n  "payer_name": null,\n  "promise_due": "2025-02-13"\n}\n```'
    assert extract.parse_json_object(fenced) == {"intent": "payment_promise", "payer_name": None,
                                                 "promise_due": "2025-02-13"}
    assert extract.parse_json_object('Here it is: {"a": 1} hope it helps') == {"a": 1}
    assert extract.parse_json_object("no json") == {} and extract.parse_json_object("[1, 2]") == {}


def test_asr_glue_is_split_only_before_raha_and_for_tak():
    assert extract.unglue_asr(WHISPER) == "Namaste Main Lantern Supply se bol Raha Hoon, kal tak 1180 Rupe Bej Dunga."
    assert extract.unglue_asr("Payment from Kapil Sibal received") == "Payment from Kapil Sibal received"


def test_whisper_transcript_gives_payer_amount_and_due_date_with_spans_into_the_original():
    f = extract.read_fixed_forms(WHISPER, TODAY)
    assert f["payer_name"] == "Lantern Supply" and f["amount_paise"] == 118000 and f["intent"] == "payment_promise"
    assert f["promise_due"] == "2025-02-13"
    start, end, _ = f["spans"]["payer_name"]
    assert WHISPER[start:end] == "Lantern Supply"
    for start, end, _ in f["spans"].values():                       # every kept span points into the original text
        assert 0 <= start < end <= len(WHISPER)


def test_model_flag_on_the_same_money_risk_stays_an_owner_approval():
    fixed = fixed_checks("We will refund the excess Rs 120.00 to your account.", commits_money=True, approval_ref=None)
    assert fixed.verdict == "needs_approval" and "money_promise_without_approval" in fixed.flags
    model = SchemaLayer("sie_guard_model", "needs_review", ("model_money_commitment",), True, "score 0.92/0.10")
    assert _agreeing_model(fixed, model).verdict == "needs_approval"
    other = SchemaLayer("sie_guard_model", "needs_review", ("model_money_commitment", "model_coercion"), True, "")
    assert _agreeing_model(fixed, other).verdict == "needs_review"             # a second, different risk still goes to review
    passed = fixed_checks("Thank you, noted.", commits_money=False, approval_ref=None)
    assert _agreeing_model(passed, model).verdict == "needs_review"            # model-only flags still go to review
