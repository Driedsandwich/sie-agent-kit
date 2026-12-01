import pytest

from t1.domains import receivables
from t1.rules import RuleEngine, lookup, render


def engine():
    return RuleEngine(receivables.load_config())


def facts(**over):
    base = {"record": {"intent": "payment_promise", "confidence": 0.9, "amount_paise": 118000, "amount_inr": "Rs 1,180.00",
                       "promise_due": None, "cues": "none", "bereavement_cue": False},
            "match": {"status": "matched", "confidence": 1.0, "reason": "r"},
            "party": {"id": "C06", "context": "routine", "reminders_sent": 0},
            "invoice": {"found": True, "id": "X", "outstanding_paise": 118000, "outstanding_inr": "Rs 1,180.00",
                        "diff_paise": None, "diff_inr": "n/a", "tolerance_paise": None, "tolerance_inr": "n/a",
                        "within_tolerance": None, "overdue_days": 10},
            "outstanding": {"total_paise": 118000, "after_paise": 118000},
            "promise": {"due_date": None, "days_until_due": None}}
    for path, value in over.items():
        node = base
        *head, last = path.split("__")
        for part in head:
            node = node[part]
        node[last] = value
    return base


def test_reminder_rules_in_order():
    e = engine()
    assert e.evaluate("reminder", facts()).rule == "send_gentle_reminder"
    assert e.evaluate("reminder", facts(party__reminders_sent=2)).value == "handoff_to_human"
    assert e.evaluate("reminder", facts(party__context="bereavement")).rule == "no_reminder_bereavement"
    assert e.evaluate("reminder", facts(record__bereavement_cue=True)).rule == "no_reminder_bereavement"
    v = e.evaluate("reminder", facts(promise__days_until_due=3, promise__due_date="2025-03-01"))
    assert (v.value, v.rule) == ("no_reminder", "no_reminder_before_promise_due") and "2025-03-01" in v.reason
    assert e.evaluate("reminder", facts(promise__days_until_due=-2, party__reminders_sent=1)).value == "send_reminder"
    assert e.evaluate("reminder", facts(match__status="no_match")).rule == "no_party_identified"
    assert e.evaluate("reminder", facts(invoice__overdue_days=0)).rule == "invoice_not_yet_due"


def test_money_variance_rule_stops_with_a_reason():
    f = facts(record__intent="payment_notice", invoice__within_tolerance=False, invoice__diff_paise=500, invoice__diff_inr="Rs 5.00",
              invoice__tolerance_inr="Rs 1.00")
    v = engine().evaluate("action", f)
    assert (v.rule, v.value) == ("payment_outside_tolerance", "hold_for_human")
    assert "Rs 5.00" in v.reason and v.hits[0].rule == v.rule


def test_later_matches_are_listed_but_only_the_first_decides():
    f = facts(record__intent="discount_request", record__confidence=0.2)
    v = engine().evaluate("action", f)
    assert v.rule == "low_extraction_confidence"
    assert "discount_needs_owner" in [h.rule for h in v.hits[1:]]


def test_engine_rejects_bad_config_and_missing_catch_all():
    with pytest.raises(ValueError):
        RuleEngine({"rule_sets": {"a": [{"name": "x", "action": "a"}, {"name": "x", "action": "b"}]}})
    with pytest.raises(ValueError):
        RuleEngine({"rule_sets": {"a": [{"name": "x"}]}})
    with pytest.raises(LookupError):
        RuleEngine({"rule_sets": {"a": [{"name": "x", "action": "a", "reason": "r",
                                         "when": [{"fact": "a", "op": "eq", "value": 1}]}]}}).evaluate("a", {"a": 2})
    with pytest.raises(ValueError):
        RuleEngine({"rule_sets": {"a": [{"name": "x", "action": "a", "reason": "r",
                                         "when": [{"fact": "a", "op": "like", "value": 1}]}]}}).evaluate("a", {"a": 2})


def test_lookup_and_render():
    assert lookup({"a": {"b": 3}}, "a.b") == 3
    with pytest.raises(KeyError):
        lookup({"a": 1}, "a.b")
    assert render("x={a.b} y={c.d}", {"a": {"b": 3}}) == "x=3 y=?"
