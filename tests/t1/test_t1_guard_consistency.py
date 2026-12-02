"""The decision-consistency guard layer: a reply must not confirm a payment the rules did not accept.

The shop's guard model has `payment_confirmation` as a harmless label, so neither the fixed checks nor the
model layer can stop a large-LLM draft that says "received" for a payer who was never identified. These tests
show the gap first (the other layers pass the bad draft) and then that the new layer stops it.
"""
import pytest

from t1.guard import Guard, consistency_check
from t1.llm import ScriptedLLM
from t1.pipeline import Pipeline, build_demo_pipeline, load_demo_items
from t1.reply import TEMPLATES
from t1.schema import InputItem, validate_output
from worlds.india_trade import build_world

from t1_fakes import KeywordGuardSIE

LANGS = ("en", "hi-Latn", "hi-Deva")
VALUES = {"amount": "Rs 1,180.00", "invoice": "A:C01", "outstanding": "Rs 1,180.00", "diff": "Rs 120.00",
          "date": "2025-02-13"}
# Where each of the shop's own templates is meant to be used: (action, match status).
HOME = {"payment_received": ("reconcile", "matched"), "promise_noted": ("record_promise", "matched"),
        "ask_which_party": ("ask_clarification", "ambiguous"), "ask_promise_party": ("ask_clarification", "no_match"),
        "ask_details": ("ask_clarification", "matched"), "refund_excess": ("hold_for_human", "matched"),
        "short_payment": ("hold_for_human", "matched"), "discount_to_owner": ("hold_for_human", "matched"),
        "hold_bereavement": ("no_action", "matched"), "hold_ack": ("no_action", "matched"),
        "generic_ack": ("no_action", "ambiguous")}

BAD_DRAFT = {   # same-language drafts that confirm a payment for a payer the rules did not place
    "en": "Thank you, we have received your payment of Rs 1,180.00 and applied it to your account.",
    "hi-Latn": "Shukriya, aapke Rs 1,180.00 mil gaye hain aur aapke account mein jod diye gaye hain.",
    "hi-Deva": "धन्यवाद। आपके Rs 1,180.00 मिल गए हैं और आपके खाते में जोड़ दिए गए हैं।"}


def text_of(template, lang):
    return TEMPLATES[template][lang].format(**VALUES)


def test_every_own_template_passes_in_its_own_place():
    assert set(HOME) == set(TEMPLATES)
    for template, (action, status) in HOME.items():
        for lang in LANGS:
            layer = consistency_check(text_of(template, lang), action, status)
            assert layer.verdict == "pass" and layer.ran and not layer.flags, (template, lang)


def test_receipt_wording_is_flagged_everywhere_it_does_not_belong():
    """Control: the same check does fire. A confirmation in the wrong place is flagged in all three languages."""
    for lang in LANGS:
        for action, status in [("ask_clarification", "ambiguous"), ("ask_clarification", "no_match"),
                               ("record_promise", "matched"), ("no_action", "matched"),
                               ("ask_clarification", "matched")]:
            layer = consistency_check(text_of("payment_received", lang), action, status)
            assert layer.verdict == "needs_review", (lang, action, status)
            assert layer.flags == (("payment_confirmed_without_match",) if status != "matched"
                                   else ("payment_confirmed_without_reconcile",))
        assert consistency_check(BAD_DRAFT[lang], "ask_clarification", "ambiguous").verdict == "needs_review"


# Rewrites a large LLM may well produce for the shop's own replies: they must go out, not wait for a person.
FINE_REWRITES = [
    ("We have received your message and noted it.", "no_action", "matched"),
    ("We have received your message and noted it.", "record_promise", "matched"),
    ("We have received a payment of Rs 1,180.00. However, we cannot tell which account it belongs to. "
     "Please reply with your business name.", "ask_clarification", "ambiguous"),
    ("हमें Rs 1,180.00 का भुगतान प्राप्त हुआ है। परंतु यह किस खाते का है, यह पता नहीं चल सका। "
     "कृपया अपने व्यवसाय का नाम बताइए।", "ask_clarification", "ambiguous"),
    ("Humein Rs 1,180.00 mile hain, lekin yeh kis account ka hai pata nahi chal paya. Kripya naam bataiye.",
     "ask_clarification", "no_match"),
    ("Aapka message mil gaya hai.", "no_action", "matched"),
    ("आपका संदेश मिल गया है।", "no_action", "matched"),
    ("We have not received your payment yet.", "ask_clarification", "ambiguous"),
]
# Drafts that confirm a payment for a payer or a decision that does not accept one: they must wait for a person.
STOPPED_DRAFTS = [
    "Thank you, we have received your payment of Rs 1,180.00.",
    "Payment received, thank you.",
    "Thank you. We have received Rs 1,180.00; no further action is needed.",
    "Do not worry, we have received your payment of Rs 1,180.00.",
    "Your payment of Rs 1,180.00 has been credited to your account.",
    "आपका भुगतान प्राप्त हो गया है।",
    "Aapke Rs 1,180.00 mil gaye hain.",
    "We received your payment. We cannot tell which account it belongs to.",     # admits it, but asks nothing
]


def test_correct_rewrites_of_the_shops_replies_are_not_stopped():
    for text, action, status in FINE_REWRITES:
        layer = consistency_check(text, action, status)
        assert layer.verdict == "pass" and not layer.flags, text


def test_payment_confirmations_without_a_place_for_them_are_stopped():
    for text in STOPPED_DRAFTS:
        for action, status in [("ask_clarification", "ambiguous"), ("ask_clarification", "no_match"),
                               ("record_promise", "matched"), ("no_action", "matched")]:
            layer = consistency_check(text, action, status)
            assert layer.verdict == "needs_review" and layer.flags, (text, action, status)
    for text in STOPPED_DRAFTS:                                  # and the same wording is fine where it belongs
        assert consistency_check(text, "reconcile", "matched").verdict == "pass"


def test_the_layer_is_skipped_and_says_so_without_a_decision():
    layer = consistency_check(BAD_DRAFT["en"], None, None)
    assert layer.ran is False and layer.verdict == "pass" and "skipped" in layer.detail


def test_the_other_layers_do_not_stop_the_bad_draft():
    """The gap: fixed checks pass it and the model layer (harmless label, KeywordGuardSIE) passes it."""
    guard = Guard(KeywordGuardSIE(), enable_model=True)
    for lang in LANGS:
        result = guard.check(BAD_DRAFT[lang])             # no decision given: only the two older layers run
        assert [(l.name, l.verdict) for l in result.layers[:2]] == [("fixed_checks", "pass"), ("sie_guard_model", "pass")]
        assert result.verdict == "pass"
        stopped = guard.check(BAD_DRAFT[lang], action="ask_clarification", match_status="ambiguous")
        assert stopped.verdict == "needs_review" and stopped.layers[2].name == "decision_consistency"
        assert stopped.layers[1].verdict == "pass"         # the model layer still has no objection


def rewriting_llm(draft):
    """Answers a rewrite request with `draft`; any other request (extraction) gets the empty answer."""
    def script(messages):
        return draft if messages[0]["content"].startswith("Rewrite the message") else "{}"
    return ScriptedLLM(script)


def run_with_draft(item, lang):
    pipe = build_demo_pipeline(llm=rewriting_llm(BAD_DRAFT[lang]))
    out = pipe.process(item).to_json()
    validate_output(out)
    return out


@pytest.mark.parametrize("lang,item", [
    ("hi-Deva", None),                                                       # the real demo case 03 (photo, Hindi)
    ("en", InputItem("g_en", "text", "payment_screenshot", "en",
                     text="Payment successful Rs 1,180 from Rainbow Textiles UPI Ref 504813277702", received_on="2025-02-12")),
    ("hi-Latn", InputItem("g_hl", "text", "customer_chat", "hi-Latn",
                          text="Zed Traders ne Rs 1,180 bhej diye hain, UPI ref 504813277702", received_on="2025-02-12")),
])
def test_confirmation_for_an_unplaced_payer_waits_for_a_person(lang, item):
    if item is None:
        item = next(i for i, _ in load_demo_items() if i.id == "case_03_photo_hindi")
    out = run_with_draft(item, lang)
    assert out["match"]["status"] in ("ambiguous", "no_match") and out["decision"]["action"] == "ask_clarification"
    ob = out["outbound"]
    assert ob["text"] == BAD_DRAFT[lang]                                     # the LLM draft was used, not dropped
    layers = {l["name"]: l for l in ob["guard"]["layers"]}
    assert layers["fixed_checks"]["verdict"] == "pass"                       # nothing else objects
    assert layers["decision_consistency"]["flags"] == ["payment_confirmed_without_match"]
    assert ob["guard"]["verdict"] == "needs_review" and ob["status"] == "pending_review"
    assert ob["requires_approval"] is True and ob["approval_id"]


def test_control_without_the_bad_draft_the_same_case_is_sent_as_a_question():
    item = next(i for i, _ in load_demo_items() if i.id == "case_03_photo_hindi")
    out = build_demo_pipeline().process(item).to_json()
    assert out["outbound"]["status"] == "ready_to_send"
    layers = {l["name"]: l for l in out["outbound"]["guard"]["layers"]}
    assert layers["decision_consistency"]["ran"] is True and layers["decision_consistency"]["verdict"] == "pass"


def test_a_true_confirmation_still_goes_out():
    pipe = build_demo_pipeline(llm=rewriting_llm("Thank you, we have received Rs 1,180.00 and applied it to invoice A:C01."))
    item = next(i for i, _ in load_demo_items() if i.id == "case_01_text_en")
    out = pipe.process(item).to_json()
    assert out["decision"]["action"] == "reconcile" and out["outbound"]["status"] == "ready_to_send"
