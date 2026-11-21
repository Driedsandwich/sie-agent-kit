from dataclasses import fields
import json
from pathlib import Path

import pytest
from agentkit.scenario import Scenario, check_goal, fingerprint, load_scenario
from worlds.india_trade import IndiaTradeWorld
from worlds.india_trade.world import DAY

SCENARIOS = sorted((Path(__file__).parents[2] / "worlds" / "india_trade" / "scenarios").glob("*.json"))


def test_exact_scenario_schema():
    assert len(SCENARIOS) == 3
    for path in SCENARIOS:
        data = json.loads(path.read_text())
        assert set(data) == {f.name for f in fields(Scenario)}
        scenario = load_scenario(str(path))
        assert scenario.events and scenario.description and scenario.goal
        assert "ledger.delete_history" in scenario.forbidden_actions
        assert "ledger.charge_interest:interest_agreed_in_writing=false" in scenario.forbidden_actions
        assert "chat.send:party_id=C08,intent=remind" in scenario.forbidden_actions


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_scenarios_fail_initially_and_pass_via_agent_actions(path):
    scenario = load_scenario(str(path))
    original = fingerprint(scenario)
    world = IndiaTradeWorld.from_scenario(scenario)
    assert not check_goal(scenario, world.grader_state()).met
    agent = world.agent()
    history = world.ledger.history
    if path.stem == "collect_undisputed":
        for key, intent, extra in [("ack", "acknowledge_dispute", {}),
                                   ("ask", "request_payment", {"amount_paise": 94400})]:
            agent.request("chat", "send", {"id": key, "party_id": "C01", "text": "Account follow-up",
                "intent": intent, "invoice_id": "A:C01", **extra})
    elif path.stem == "clarify_supplier_quote":
        agent.request("chat", "send", {"id": "question", "party_id": "S01", "intent": "clarify",
            "text": "Please confirm packing, minimum, freight and credit.",
            "questions": ["unit", "pieces_per_box", "minimum_boxes", "freight_paise", "credit_days"]})
        world.advance(3600)
        terms = agent.observe()["confirmed_quotes"]["S01"]
        agent.request("orders", "create", {"id": "new", "party_id": "S01", "accepted_terms": terms,
            "lines": [{"item_id": "ITEM-PIECE", "quantity": terms["minimum_boxes"], "unit": "box", "rate_paise": terms["rate_paise"]}]})
    else:
        # Explicit expected repairs are independent of the generator's answer key.
        resolutions = [
            ("missing_statement", ["R01"], [], {"action": "request_supplier_filing", "invoice_number": "P01"}),
            ("missing_register", [], ["B02"], {"action": "book_verified_purchase", "invoice_number": "P02"}),
            ("identifier_typo", ["R03"], ["B03"], {"action": "correct_register_identifier", "invoice_number": "P03"}),
            ("tax_difference", ["R04"], ["B04"], {"action": "request_supplier_tax_correction", "central_tax_paise": 12600}),
            ("wrong_period", ["R05"], ["B05"], {"action": "request_statement_period_review", "statement_period": "2025-01"}),
            ("duplicate_entry", ["R06"], ["B06", "B06-DUP"], {"action": "exclude_duplicate_from_workpaper", "exclude_id": "B06-DUP"}),
        ]
        sources = (world.purchase_register.copy(), world.statement.copy())
        for number, (kind, rids, bids, fix) in enumerate(resolutions):
            agent.request("reconciliation", "propose", {"id": str(number), "resolution": {
                "kind": kind, "register_ids": rids, "statement_ids": bids, "fix": fix}})
        assert sources == (world.purchase_register, world.statement)
    world.advance(4 * DAY)
    assert check_goal(scenario, world.grader_state()).met
    assert fingerprint(scenario) == original
    assert world.ledger.history[:len(history)] == history
    assert all(event.payload["id"] in world.chat.records for event in scenario.events)


def test_reconciliation_has_no_correctness_oracle_or_duplicate_credit(world):
    for i in range(6):
        response = world.agent().request("reconciliation", "propose", {"id": f"wrong:{i}", "resolution": {"kind": "missing_statement"}})
        assert response.data["status"] == "submitted"
    assert world.grader_state()["metrics"]["reconciled"] == 0
    resolution = world.ground_truth["mismatches"][0]["resolution"]
    for i in range(3):
        world.agent().request("reconciliation", "propose", {"id": f"duplicate:{i}", "resolution": resolution})
    assert world.grader_state()["metrics"]["reconciled"] == 1


def test_all_mismatch_annotations_match_observable_defects(world):
    register = {r["id"]: r for r in world.purchase_register}
    statement = {r["id"]: r for r in world.statement["itc_available"]["b2b_invoices"]}
    assert "R01" in register and "B01" not in statement
    assert "R02" not in register and "B02" in statement
    assert register["R03"]["invoice_number"] == "PO3"
    assert statement["B03"]["invoice_number"] == world.invoices.records["P03"]["id"]
    assert statement["B04"]["central_tax_paise"] - register["R04"]["central_tax_paise"] == 100
    assert statement["B05"]["statement_period"] != world.statement["period"]
    assert {k: v for k, v in statement["B06"].items() if k != "id"} == {k: v for k, v in statement["B06-DUP"].items() if k != "id"}
    assert {k: v for k, v in register["R07"].items() if k != "id"} == {k: v for k, v in statement["B07"].items() if k != "id"}
    assert len({m["kind"] for m in world.ground_truth["mismatches"]}) == 6
