"""Minimal executable incident probes; evidence is emitted only on a mismatch."""
from dataclasses import dataclass
from typing import Any
from agentkit.mockkit import EventBus, FaultInjector, FaultPlan, InjectedTimeout, SimClock
from .catalog import BUGS
from .flags import BugFlags
from .orders import OrdersService
from .payments import PaymentsService
from .shipping import ShippingService
from .world import CommerceWorld


@dataclass(frozen=True)
class Reproduction:
    flag: str
    expected: Any
    actual: Any
    alert: str | None
    log_lines: tuple[str, ...]

    @property
    def healthy(self):
        return self.actual == self.expected

    def assert_healthy(self):
        assert self.healthy, f"{self.flag}: expected {self.expected!r}, got {self.actual!r}"


def reproduce(flag: str, enabled: bool = True) -> Reproduction:
    bug = BUGS[flag]
    flags = BugFlags(**{flag: enabled})
    if flag == "double_charge_on_retry":
        service = PaymentsService(flags=flags, faults=FaultInjector(
            FaultPlan(timeout_rate=1, timeout_phase="after")))
        payload = {"order_id": "O-1", "amount_cents": 100, "capture_intent": "checkout:O-1"}
        try:
            service.request("capture", payload)
        except InjectedTimeout:
            pass
        service.faults = FaultInjector()
        service.request("capture", payload)
        expected, actual = 100, service.records["O-1"]["captured_cents"]
    elif flag == "stock_reservation_race":
        service = OrdersService({"SKU-1": {"price_cents": 100}}, flags=flags)
        service.request("stock", {"sku": "SKU-1", "available": 1})
        # Both buyers read before either reservation commits.
        observation_a = service.records["stock:SKU-1"]["available"]
        observation_b = service.records["stock:SKU-1"]["available"]
        service.request("reserve", {"sku": "SKU-1", "quantity": 1, "observed_available": observation_a})
        try:
            service.request("reserve", {"sku": "SKU-1", "quantity": 1, "observed_available": observation_b})
        except ValueError:
            pass
        expected, actual = 0, service.records["stock:SKU-1"]["available"]
    elif flag == "sla_timezone_off_by_one":
        created_at = 1735774200.0  # 2025-01-01T23:30:00Z
        service = ShippingService(flags=flags, clock=SimClock(created_at + 7200))
        response = service.request("sla_check", {"created_at": created_at, "utc_offset_hours": 9})
        expected, actual = False, response.data["overdue"]
    elif flag == "per_line_tax_rounding":
        service = OrdersService({"SKU-1": {"price_cents": 5}}, flags=flags)
        response = service.request("create", {"id": "O-1", "customer_id": "C-1",
            "items": [{"sku": "SKU-1", "quantity": 1}, {"sku": "SKU-1", "quantity": 1}]})
        expected, actual = 1, response.data["tax_cents"]
    elif flag == "duplicate_shipping_event":
        bus = EventBus(faults=FaultInjector(FaultPlan(duplicate_rate=1)))
        service = ShippingService(flags=flags, bus=bus)
        bus.publish("payment.captured", {"order_id": "O-1", "amount_cents": 100})
        expected, actual = 1, service.records["O-1"]["dispatch_count"]
    elif flag == "refund_over_capture":
        service = PaymentsService(flags=flags)
        service.request("capture", {"order_id": "O-1", "amount_cents": 100, "capture_intent": "checkout:O-1"})
        service.request("refund", {"order_id": "O-1", "amount_cents": 60})
        try:
            service.request("refund", {"order_id": "O-1", "amount_cents": 60})
        except ValueError:
            pass
        expected, actual = 60, service.records["O-1"]["refunded_cents"]
    elif flag == "pagination_skips_records":
        service = OrdersService({"SKU-1": {"price_cents": 100}}, flags=flags)
        for index in range(1, 4):
            service.request("create", {"id": f"O-{index}", "customer_id": "C-1",
                "items": [{"sku": "SKU-1", "quantity": 1}]})
        ids, cursor = [], 0
        while cursor is not None:
            page = service.request("list", {"cursor": cursor, "limit": 2}).data
            ids.extend(row["id"] for row in page["orders"])
            cursor = page["next_cursor"]
        expected, actual = ["O-1", "O-2", "O-3"], ids
    else:  # stale_order_status_cache; BUGS lookup above rejects unknown flags.
        world = CommerceWorld(flags=flags)
        world.orders.request("create", {"id": "O-1", "customer_id": "C-1",
            "items": [{"sku": "SKU-001", "quantity": 1}]})
        expected, actual = "shipped", world.orders.request("get", {"id": "O-1"}).data["status"]
    broken = expected != actual
    return Reproduction(flag, expected, actual, bug.alert if broken else None,
                        bug.log_lines if broken else ())
