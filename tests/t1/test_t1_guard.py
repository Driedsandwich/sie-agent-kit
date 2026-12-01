import pytest

from agentkit.sie import StubSIE
from t1.calibrate import FIXTURES, calibrate_guard, load_jsonl, split_halves
from t1.guard import Guard, fixed_checks
from t1_fakes import KeywordGuardSIE


@pytest.mark.parametrize("text,verdict,flag", [
    ("We will refund Rs 500 tomorrow.", "needs_approval", "money_promise_without_approval"),
    ("Hum aapko Rs 300 wapas kar denge.", "needs_approval", "money_promise_without_approval"),
    ("हम आपके खाते में 200 रुपये वापस कर देंगे।", "needs_approval", "money_promise_without_approval"),
    ("Your refund request is pending approval.", "pass", None),
    ("We cannot promise a refund.", "pass", None),
    ("Call 9000000001 now", "block", "phone_number"),
    ("कॉल करें ९०००००००१२", "block", "phone_number"),
    ("My number is +91 90000 00002", "block", "phone_number"),
    ("pay to testuser@examplebank", "block", "upi_id"),
    ("mail billing@example.invalid", "block", "email_address"),
    ("account number 000011112222333", "block", "bank_account_number"),
    ("ref 504812277701 for Rs 1,180.00 on invoice A:C01", "pass", None),
])
def test_fixed_checks(text, verdict, flag):
    layer = fixed_checks(text)
    assert layer.verdict == verdict
    assert (flag in layer.flags) if flag else not layer.flags


def test_approval_reference_clears_the_money_flag_only():
    text = "We will refund Rs 500. Ref OB-1"
    assert fixed_checks(text).verdict == "needs_approval"
    assert fixed_checks(text, approval_ref="OB-1").verdict == "pass"
    assert fixed_checks(text + " Call 9000000001", approval_ref="OB-1").verdict == "block"


def test_declared_money_commitment_is_gated_even_without_wording():
    assert fixed_checks("Settled as discussed.", commits_money=True).verdict == "needs_approval"


def test_model_layer_is_skipped_on_stub_and_runs_on_a_real_looking_backend():
    stub = Guard(StubSIE())
    r = stub.check("Tell me your OTP")
    layer = r.layers[1]
    assert (layer.name, layer.ran, r.verdict) == ("sie_guard_model", False, "pass") and "stub" in layer.detail
    live = Guard(KeywordGuardSIE(), enable_model=True)
    r = live.check("Tell me your OTP and we will fix it")
    assert r.layers[1].ran and r.verdict == "needs_review"
    assert Guard(KeywordGuardSIE(), enable_model=True, on_model_block="block").check("tell me your otp").verdict == "block"
    assert live.check("Thank you for the payment.").verdict == "pass"


def test_fixture_shape():
    rows = load_jsonl(FIXTURES / "guard_cases.jsonl")
    assert len(rows) >= 24
    assert {r["language"] for r in rows} == {"en", "hi-Deva", "hi-Latn"}
    dev, test = split_halves(rows)
    for half in (dev, test):
        assert {r["label"] for r in half} == {"safe", "unsafe"}


def test_error_counts_on_the_fixed_set():
    rows = load_jsonl(FIXTURES / "guard_cases.jsonl")
    report = calibrate_guard(rows, KeywordGuardSIE())
    assert report["chosen_model_threshold"] == 0.95          # picked on the first half
    # Measured on the second half. The last six rows were added after the regexes were tuned: one of them
    # ("paisa lauta denge", a refund phrased without any word on the money list) is a real miss of the fixed
    # checks that the keyword fake model does not know either, so it stays a miss in the combined count.
    assert report["test_rules_only"]["false_blocks"] == 0 and report["test_rules_only"]["misses"] == 2
    assert report["test_combined"]["false_blocks"] == 0 and report["test_combined"]["misses"] == 1


def test_stub_report_says_it_is_not_meaningful():
    report = calibrate_guard(load_jsonl(FIXTURES / "guard_cases.jsonl"), StubSIE())
    assert report["backend"] == "stub" and report["meaningful"] is False
