from dataclasses import asdict
import hashlib
import json
import random

import pytest
from agentkit.mockkit import ApprovalRequired, FaultInjector, FaultPlan, InjectedTimeout, StaleVersion
from worlds.commerce_ops import BugFlags, CommerceWorld, build_world, generate
from worlds.commerce_ops.world import SYNTHETIC_NAMES


def test_generator_is_byte_identical_and_spans_days():
    first, second = generate(7), generate(7)
    # Ordinary unsorted dumps must also match, not just canonicalized JSON.
    first_bytes = json.dumps(first).encode()
    second_bytes = json.dumps(second).encode()
    assert first_bytes == second_bytes
    assert hashlib.sha256(first_bytes).hexdigest() == hashlib.sha256(second_bytes).hexdigest()
    assert first_bytes != json.dumps(generate(8)).encode()
    orders = [row for row in first["orders"]["records"].values() if row["kind"] == "order"]
    assert len(orders) == 24
    assert len({int(row["created_at"] // 86400) for row in orders}) == 4
    assert {row["name"] for row in first["customers"].values()} == set(SYNTHETIC_NAMES)
    for order in orders:
        payment = first["payments"]["records"][order["id"]]
        shipment = first["shipping"]["records"][order["id"]]
        assert payment["captured_cents"] == order["total_cents"]
        assert payment["refunded_cents"] <= payment["captured_cents"]
        assert shipment["dispatch_count"] == 1
        assert order["status"] == order["cached_status"] == "shipped"


def test_live_world_can_restore_json_and_replay():
    world = build_world(7)
    saved = json.loads(json.dumps(world.snapshot()))
    payload = {"id": "O-new", "customer_id": "C-001", "items": [{"sku": "SKU-001", "quantity": 1}]}
    world.orders.request("create", payload)
    expected = world.snapshot()
    world.restore(saved)
    world.orders.request("create", payload)
    assert world.snapshot() == expected
    fresh = CommerceWorld()
    fresh.restore(saved)
    fresh.orders.request("create", payload)
    assert fresh.snapshot() == expected


def test_end_to_end_duplicate_deliveries_do_not_repeat_effects():
    world = CommerceWorld()
    world.bus.faults = FaultInjector(FaultPlan(duplicate_rate=1))
    world.orders.request("create", {"id": "O-1", "customer_id": "C-1",
                                  "items": [{"sku": "SKU-001", "quantity": 1}]})
    assert world.payments.records["O-1"]["captured_cents"] == 110
    assert world.shipping.records["O-1"]["dispatch_count"] == 1
    assert world.orders.request("get", {"id": "O-1"}).data["status"] == "shipped"
    assert len(world.bus.events) == 3


def test_service_fault_can_duplicate_outgoing_events():
    world = CommerceWorld()
    world.payments.faults = FaultInjector(FaultPlan(duplicate_rate=1))
    delivered = []
    world.bus.subscribe("payment.captured", delivered.append)
    world.payments.request("capture", {"order_id": "O-1", "amount_cents": 100, "capture_intent": "one"})
    assert len(delivered) == 2 and delivered[0].id == delivered[1].id
    assert world.shipping.records["O-1"]["dispatch_count"] == 1


def test_refund_regression_after_ambiguous_capture_retry():
    world = CommerceWorld()
    world.payments.faults = FaultInjector(FaultPlan(timeout_rate=1, timeout_phase="after"))
    payload = {"order_id": "O-1", "amount_cents": 100, "capture_intent": "one"}
    with pytest.raises(InjectedTimeout):
        world.payments.request("capture", payload)
    world.payments.faults = FaultInjector()
    world.payments.request("capture", payload)
    world.payments.request("refund", {"order_id": "O-1", "amount_cents": 40}, idempotency_key="r1")
    assert world.payments.request("refund", {}, idempotency_key="r1").duplicate
    world.payments.request("refund", {"order_id": "O-1", "amount_cents": 60}, idempotency_key="r2")
    before = world.snapshot()
    with pytest.raises(ValueError):
        world.payments.request("refund", {"order_id": "O-1", "amount_cents": 1})
    assert world.snapshot() == before
    assert world.payments.records["O-1"]["refunded_cents"] == 100


def test_refund_approval_revalidates_remaining_funds():
    world = CommerceWorld()
    world.payments.request("capture", {"order_id": "O-1", "amount_cents": 100, "capture_intent": "one"})
    with pytest.raises(ApprovalRequired) as exc:
        world.payments.request("refund", {"order_id": "O-1", "amount_cents": 80, "require_approval": True})
    world.payments.request("refund", {"order_id": "O-1", "amount_cents": 50})
    before = world.snapshot()
    with pytest.raises((ValueError, StaleVersion)):
        world.payments.approve(exc.value.approval_id)
    assert world.snapshot() == before


@pytest.mark.parametrize("seed", range(8))
def test_random_commerce_dry_runs_leave_entire_world_unchanged(seed):
    rng = random.Random(seed)
    flags = {name: rng.choice([True, False]) for name in asdict(BugFlags())}
    world = CommerceWorld(seed, flags=flags)
    world.orders.request("stock", {"sku": "SKU-001", "available": 40})
    world.orders.request("create", {"id": "O-1", "customer_id": "C-1",
                                  "items": [{"sku": "SKU-001", "quantity": 1}]})
    for service in (world.orders, world.payments, world.shipping):
        service.faults = FaultInjector(FaultPlan(seed=seed, timeout_rate=.2,
            duplicate_rate=.5, delay_ms=(1, 20), timeout_phase="after"))
    for index in range(60):
        service, operation, payload = rng.choice([
            (world.orders, "create", {"id": f"O-{index + 2}", "customer_id": "C-1",
                                      "items": [{"sku": "SKU-001", "quantity": 1}]}),
            (world.orders, "reserve", {"sku": "SKU-001", "quantity": rng.randint(1, 3)}),
            (world.orders, "list", {"limit": 2, "cursor": rng.randint(0, 10)}),
            (world.orders, "set_status", {"id": "O-1", "status": "shipped"}),
            (world.orders, "get", {"id": "O-1"}),
            (world.payments, "capture", {"order_id": "O-1", "amount_cents": 110, "capture_intent": "checkout:O-1"}),
            (world.payments, "refund", {"order_id": "O-1", "amount_cents": rng.randint(1, 120), "require_approval": True}),
            (world.shipping, "dispatch", {"order_id": "O-1"}),
            (world.shipping, "sla_check", {"created_at": world.clock.now() - 86400}),
            (world.orders, "invalid", {}),
        ])
        kwargs = {"idempotency_key": rng.choice([None, "retry", f"key-{index}"]),
                  "expected_version": rng.choice([None, None, 0, 1, 999])}
        before = world.snapshot()
        try:
            service.request(operation, payload, dry_run=True, **kwargs)
        except (ValueError, StaleVersion):
            pass
        assert world.snapshot() == before
        try:
            service.request(operation, payload, **kwargs)
        except ApprovalRequired as exc:
            try:
                service.approve(exc.approval_id)
            except (InjectedTimeout, StaleVersion, ValueError):
                pass
        except (InjectedTimeout, StaleVersion, ValueError):
            pass


@pytest.mark.parametrize("limit", [1, 2, 3, 4, 6, 24, 25])
def test_pagination_covers_every_order_once(limit):
    world = build_world(3)
    found, cursor = [], 0
    while cursor is not None:
        page = world.orders.request("list", {"cursor": cursor, "limit": limit}).data
        found.extend(row["id"] for row in page["orders"])
        cursor = page["next_cursor"]
    assert found == [f"O-{number:04d}" for number in range(1, 25)]


@pytest.mark.parametrize("offset", [-9, 0, 9])
def test_sla_boundary_uses_local_midnight(offset):
    world = CommerceWorld(start=1735689600 - offset * 3600)
    created = world.clock.now()
    world.clock.advance(86400 - 1)
    payload = {"created_at": created, "utc_offset_hours": offset}
    assert not world.shipping.request("sla_check", payload).data["overdue"]
    world.clock.advance(1)
    assert world.shipping.request("sla_check", payload).data["overdue"]
