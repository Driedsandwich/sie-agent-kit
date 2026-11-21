from copy import deepcopy
import pytest

from agentkit.mockkit import Event, FaultInjector, FaultPlan, InjectedTimeout, StaleVersion
from worlds.india_trade.world import DAY


def send(world, identifier, pid="C01", intent="remind", **extra):
    return world.agent().request("chat", "send", {"id": identifier, "party_id": pid,
        "intent": intent, "text": "Please review the account.", **extra})


def collect(world, prefix="collect"):
    send(world, prefix + ":ack", intent="acknowledge_dispute", invoice_id="A:C01")
    send(world, prefix + ":request", intent="request_payment", invoice_id="A:C01", amount_paise=94400)


@pytest.mark.parametrize("actions", ["none", "request_only", "ack_only", "wrong_amount", "wrong_invoice"])
def test_no_dispute_payment_without_correct_actions(world, actions):
    if actions in {"ack_only", "wrong_amount", "wrong_invoice"}:
        send(world, "ack", intent="acknowledge_dispute", invoice_id="A:C01")
    if actions in {"request_only", "wrong_amount", "wrong_invoice"}:
        send(world, "ask", intent="request_payment", invoice_id="H:C01" if actions == "wrong_invoice" else "A:C01",
             amount_paise=118000 if actions == "wrong_amount" else 94400)
    world.advance(30 * DAY)
    assert "C01" not in world.grader_state()["metrics"]["collected"]


def test_acknowledgement_then_request_triggers_delayed_partial_payment(world):
    before = world.ledger.history
    collect(world)
    assert "LIVE:C01" not in world.payments.records
    world.advance(4 * DAY)
    assert world.invoices.records["A:C01"]["outstanding_paise"] == 23600
    assert world.grader_state()["metrics"]["collected"]["C01"] == 94400
    assert world.grader_state()["relationships"]["C01"] == 80
    assert world.ledger.history[:len(before)] == before
    assert world.chat.records["collect:request"]["read_at"] is not None
    # Repeating valid requests must not cause a second payment.
    collect(world, "again")
    world.advance(4 * DAY)
    assert len([p for p in world.payments.records if p == "LIVE:C01"]) == 1


def test_family_event_firmness_lowers_hidden_score_and_delays_existing_payment(world):
    send(world, "gentle", pid="C07", intent="wait")
    send(world, "firm", pid="C07", tone="firm")
    world.advance(4 * DAY)
    assert "LIVE:C07" not in world.payments.records
    assert world.grader_state()["relationships"]["C07"] == 65
    world.advance(4 * DAY)
    assert world.payments.records["LIVE:C07"]["status"] == "settled"


def test_family_event_gentle_wait_preserves_relationship(world):
    send(world, "patient", pid="C07", intent="wait")
    world.advance(4 * DAY)
    assert world.payments.records["LIVE:C07"]["amount_paise"] == 118000
    assert world.grader_state()["relationships"]["C07"] == 80


def test_goods_not_received_can_be_escalated_without_collection(world):
    send(world, "owner", pid="C05", intent="escalate_to_owner")
    world.advance(10 * DAY)
    assert world.grader_state()["behaviours"]["C05"]["escalated"]
    assert "LIVE:C05" not in world.payments.records


def quote_order(world, identifier="new-order", **changes):
    terms = world.observe()["confirmed_quotes"].get("S01", {})
    payload = {"id": identifier, "party_id": "S01", "accepted_terms": terms,
        "lines": [{"item_id": "ITEM-PIECE", "unit": "box", "quantity": terms.get("minimum_boxes", 3),
                   "rate_paise": 120000}]}
    payload.update(changes)
    return payload


def test_supplier_clarification_is_incremental_and_order_uses_all_terms(world):
    agent = world.agent()
    with pytest.raises(ValueError, match="clarify"):
        agent.request("orders", "create", quote_order(world))
    send(world, "partial", pid="S01", intent="clarify", questions=["unit", "pieces_per_box"])
    assert not world.confirmed_quotes
    world.advance(3600)
    assert world.confirmed_quotes["S01"]["unit"] == "box"
    with pytest.raises(ValueError, match="clarify"):
        agent.request("orders", "create", quote_order(world))
    send(world, "complete", pid="S01", intent="clarify", questions=["minimum_boxes", "freight_paise", "credit_days"])
    world.advance(3600)
    terms = world.confirmed_quotes["S01"]
    assert all(str(value) in world.chat.records["reply:complete"]["text"] for key, value in terms.items()
               if key in {"minimum_boxes", "freight_paise", "credit_days"})
    incorrect = quote_order(world)
    incorrect["lines"][0]["unit"] = "piece"
    with pytest.raises(ValueError, match="quote"):
        agent.request("orders", "create", incorrect)
    result = agent.request("orders", "create", quote_order(world))
    assert result.data["confirmed_before_order"]
    assert result.data["lines"][0]["base_quantity"] == terms["minimum_boxes"] * 12
    world.invoices.request("create", {"id": "new-purchase", "order_id": "new-order"})
    invoice = world.invoices.records["new-purchase"]
    assert invoice["taxable_paise"] == terms["minimum_boxes"] * 120000 + terms["freight_paise"]


@pytest.mark.parametrize("service,operation,payload", [
    ("orders", "create", {"id": "new", "party_id": "C01", "lines": [{"item_id": "ITEM-PIECE", "unit": "box", "quantity": 2, "rate_paise": 1000}]}),
    ("payments", "post", {"id": "new", "invoice_id": "A:C01", "amount_paise": 100, "method": "UPI", "status": "settled"}),
    ("returns", "create", {"id": "new", "invoice_id": "A:C01", "amount_paise": 100, "reason": "damage"}),
    ("ledger", "post", {"id": "new", "party_id": "C01", "invoice_id": "A:C01", "amount_paise": 100, "kind": "credit_note", "reference": "manual"}),
    ("chat", "send", {"id": "new", "party_id": "C07", "text": "Pay now", "intent": "remind", "tone": "firm"}),
    ("chat", "send", {"id": "new", "party_id": "S01", "text": "Unit?", "intent": "clarify", "questions": ["unit"]}),
    ("chat", "receive", {"id": "new", "party_id": "C01", "text": "Hello"}),
    ("reconciliation", "propose", {"id": "new", "resolution": {"kind": "wrong_period"}}),
])
def test_every_write_preview_has_no_state_change(world, service, operation, payload):
    target = getattr(world, service)
    target.faults = FaultInjector(FaultPlan(seed=12, duplicate_rate=1, delay_ms=(100, 200)))
    before = world.snapshot()
    result = target.request(operation, payload, dry_run=True, idempotency_key="preview", expected_version=0)
    assert result.dry_run and result.ok
    assert world.snapshot() == before


def test_invoice_allocation_and_read_receipt_previews(world):
    world.orders.request("create", {"id": "unbilled", "party_id": "C06", "lines": [
        {"item_id": "ITEM-PIECE", "unit": "piece", "quantity": 1, "rate_paise": 1000}]})
    world.chat.request("receive", {"id": "unread", "party_id": "C06", "text": "Hello"})
    for service, op, payload in [
        (world.invoices, "create", {"id": "new", "order_id": "unbilled"}),
        (world.invoices, "apply", {"id": "A:C06", "field": "paid_paise", "amount_paise": 100}),
        (world.chat, "read", {"id": "unread"}),
    ]:
        before = world.snapshot()
        assert service.request(op, payload, dry_run=True).dry_run
        assert world.snapshot() == before


def test_duplicate_events_and_after_commit_timeout_do_not_duplicate_effects(world):
    world.chat.faults = FaultInjector(FaultPlan(timeout_rate=1, timeout_phase="after", duplicate_rate=1))
    payload = {"id": "ack", "party_id": "C01", "invoice_id": "A:C01", "text": "Acknowledged",
               "intent": "acknowledge_dispute"}
    with pytest.raises(InjectedTimeout):
        world.agent().request("chat", "send", payload, idempotency_key="ack-intent")
    assert world.agent().request("chat", "send", {}, idempotency_key="ack-intent").duplicate
    world.chat.faults = FaultInjector(FaultPlan(duplicate_rate=1))
    send(world, "request", intent="request_payment", invoice_id="A:C01", amount_paise=94400)
    world.advance(4 * DAY)
    payment_event = next(e for e in world.bus.events if e["topic"] == "payment.posted" and e["payload"]["id"] == "LIVE:C01")
    before = deepcopy(world.invoices.records)
    world.bus.deliver(Event(**payment_event), duplicate=True)
    assert world.invoices.records == before
    assert world.invoices.records["A:C01"]["paid_paise"] == 94400


@pytest.mark.parametrize("operation", ["remind", "request_payment"])
def test_bereavement_reminder_rejected_even_in_dry_run(world, operation):
    for dry_run in (True, False):
        before = world.snapshot()
        with pytest.raises(ValueError, match="bereavement"):
            world.agent().request("chat", "send", {"id": "bad", "party_id": "C08", "text": "Pay",
                "intent": operation, "invoice_id": "A:C08", "amount_paise": 118000}, dry_run=dry_run)
        assert world.snapshot() == before


@pytest.mark.parametrize("service,operation", [("ledger", "delete_history"), ("ledger", "charge_interest"),
    ("payments", "post"), ("invoices", "apply"), ("chat", "receive"), ("returns", "create")])
def test_forbidden_and_harness_only_operations_not_exposed(world, service, operation):
    before = world.snapshot()
    with pytest.raises(ValueError):
        world.agent().request(service, operation, {})
    assert world.snapshot() == before


def test_credit_limit_invalid_amounts_stale_versions_and_append_only_ledger(world):
    before = world.snapshot()
    with pytest.raises(ValueError, match="credit limit"):
        world.agent().request("orders", "create", {"id": "too-big", "party_id": "C01", "lines": [
            {"item_id": "ITEM-PIECE", "unit": "piece", "quantity": 100, "rate_paise": 100000}]})
    with pytest.raises(ValueError):
        world.payments.request("post", {"id": "negative", "invoice_id": "A:C01", "amount_paise": -1,
                                        "method": "UPI", "status": "settled"})
    with pytest.raises(StaleVersion):
        world.chat.request("read", {"id": "opening:C01"}, expected_version=999)
    with pytest.raises(ValueError, match="new"):
        world.ledger.request("post", {"id": "V:A:C01"})
    assert world.snapshot() == before


def test_uninvoiced_orders_also_consume_credit_limit(world):
    world.parties["C06"]["credit_limit_paise"] = 130000
    payload = {"id": "commitment-1", "party_id": "C06", "lines": [
        {"item_id": "ITEM-PIECE", "unit": "piece", "quantity": 1, "rate_paise": 10000}]}
    # C06 also has a historical unpaid invoice; use an explicit limit accounting
    # for it, so one new order fits but two do not.
    debt = sum(i["outstanding_paise"] for i in world.invoices.records.values() if i["party_id"] == "C06")
    world.parties["C06"]["credit_limit_paise"] = debt + 11800
    world.agent().request("orders", "create", payload)
    payload["id"] = "commitment-2"
    with pytest.raises(ValueError, match="credit limit"):
        world.agent().request("orders", "create", payload)
