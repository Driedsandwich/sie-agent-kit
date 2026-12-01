from datetime import date

import pytest

from agentkit.trace import MemoryTraceSink
from t1.extract import Extractor, parse_amounts, parse_dates, parse_quantities, read_fixed_forms
from t1.llm import ScriptedLLM
from t1_fakes import OverlapSIE

TODAY = date(2025, 2, 12)   # a Wednesday


@pytest.mark.parametrize("text,paise", [
    ("Rs 1,180/-", 118000), ("₹1,50,000", 15000000), ("INR 944.00", 94400), ("Rs. 2 lakh", 20000000),
    ("1.5 crore rupaye", 1500000000), ("₹ १,१८०", 118000), ("5000/-", 500000), ("1,180 rupaye bhej dunga", 118000),
    ("रु 2,500", 250000), ("Rs 12.5", 1250),
])
def test_amounts(text, paise):
    assert parse_amounts(text)[0].paise == paise


def test_amounts_ignore_reference_numbers_and_do_not_double_count():
    hits = parse_amounts("UPI/CR/504812277701/NAME/Rs 1,180/-")
    assert [h.paise for h in hits] == [118000]
    assert parse_amounts("no money here 12345") == []


def test_quantities_exclude_amounts():
    q = parse_quantities("50 kg aur 3 boxes, total Rs 500 pcs")
    assert [(x["quantity"], x["unit"]) for x in q] == [("50", "kg"), ("3", "box")]
    assert parse_quantities("५ किलो चीनी")[0]["unit"] == "kg"


def test_dates_resolve_against_the_given_day():
    assert parse_dates("kal tak", TODAY)[0][0] == "2025-02-13"
    assert parse_dates("by tomorrow", TODAY)[0][0] == "2025-02-13"
    assert parse_dates("Friday ko", TODAY)[0][0] == "2025-02-14"
    assert parse_dates("बुधवार", TODAY)[0][0] == "2025-02-19"          # same weekday -> next week
    assert parse_dates("on 12/02/2025", TODAY)[0][0] == "2025-02-12"
    assert parse_dates("due 2025-03-01", TODAY)[0][0] == "2025-03-01"


def test_fixed_forms_read_each_language():
    en = read_fixed_forms("UPI/CR/504812277701/SYNTH ZED COPR SUPLY/Rs 1,180/-", TODAY)
    assert (en["intent"], en["amount_paise"], en["payer_name"]) == ("payment_notice", 118000, "SYNTH ZED COPR SUPLY")
    hl = read_fixed_forms("Namaste, main Lantern Supply se bol raha hu. Kal tak 1,180 rupaye bhej dunga.", TODAY)
    assert (hl["intent"], hl["payer_name"], hl["promise_due"]) == ("payment_promise", "Lantern Supply", "2025-02-13")
    hd = read_fixed_forms("भुगतान सफल\n₹ १,१८०\nभेजने वाला: ज़ेड ट्रेडर्स\nUPI संदर्भ: 504813277702", TODAY)
    assert (hd["intent"], hd["amount_paise"], hd["payer_name"]) == ("payment_notice", 118000, "ज़ेड ट्रेडर्स")
    assert read_fixed_forms("Ghar mein shok hai", TODAY)["intent"] == "hold_request"
    assert read_fixed_forms("Please give a discount of Rs 200", TODAY)["intent"] == "discount_request"


def test_stub_sie_extraction_is_not_trusted():
    sink = MemoryTraceSink()
    rec, _ = Extractor(sie=None).extract("i", "Rs 500 UPI/CR/1/ABC STORE/", TODAY, sink, "r", 0)
    assert rec.tiers == ("fixed_form_readers",)


def test_low_confidence_escalates_to_sie_then_llm():
    text = "Mango Depot ne kuch bheja"
    sie = OverlapSIE([{"label": "party name", "text": "Mango Depot", "score": 0.9}])
    llm = ScriptedLLM([("Mango", '{"amount_paise": 50000, "promise_due": "bad-date"}')])
    sink = MemoryTraceSink()
    rec, step = Extractor(sie, llm=llm, use_sie=True).extract("i", text, TODAY, sink, "r", 0)
    events = sink.events("r")
    assert [e.kind for e in events] == ["rule", "small_model", "large_model"]
    assert [e.escalated for e in events] == [True, True, False]
    assert (rec.payer_name, rec.amount_paise, rec.promise_due) == ("Mango Depot", 50000, None)
    assert len(llm.calls) == 1 and step == 3
    sources = {e["field"]: e["extracted_by"] for e in rec.evidence}
    assert sources["payer_name"].startswith("sie_extract") and sources["amount_paise"].startswith("llm_extract")


def test_confident_rule_read_never_calls_models():
    llm, sie = ScriptedLLM(), OverlapSIE()
    sink = MemoryTraceSink()
    Extractor(sie, llm=llm, use_sie=True).extract("i", "UPI/CR/504812277701/ABC STORE/Rs 1,180/-", TODAY, sink, "r", 0)
    assert llm.calls == [] and sie.calls == []


def test_payer_labels_need_word_boundaries():
    # "by tomorrow" must not be read as "paid by <name>"; the world's standard promise sentence has no payer.
    assert "payer_name" not in read_fixed_forms("I will pay INR 1180.00 by tomorrow.", TODAY)
    assert read_fixed_forms("Received from Mango Depot Rs 500", TODAY)["payer_name"] == "Mango Depot"
