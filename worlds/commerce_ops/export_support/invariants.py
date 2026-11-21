"""Business contracts checked separately from the minimal incident probes."""
from datetime import datetime, timedelta, timezone
import unittest

from commerce_ops import CommerceWorld
from commerce_ops.orders import OrdersService
from commerce_ops.payments import PaymentsService
from commerce_ops.shipping import ShippingService
from commerce_ops.runtime import EventBus, SimClock


class Invariants(unittest.TestCase):
    def test_double_charge_on_retry(self):
        service = PaymentsService()
        payload = {"order_id": "O", "amount_cents": 300, "capture_intent": "checkout"}
        service.request("capture", payload)
        restored = PaymentsService()
        restored.restore(service.snapshot())
        restored.request("capture", payload)
        self.assertEqual(restored.records["O"]["captured_cents"], 300)
        with self.assertRaises(ValueError):
            restored.request("capture", dict(payload, amount_cents=301))
        restored.request("capture", dict(payload, capture_intent="additional"))
        self.assertEqual(restored.records["O"]["captured_cents"], 600)

    def test_stock_reservation_race(self):
        service = OrdersService({"A": {"price_cents": 100}})
        service.request("stock", {"sku": "A", "available": 3})
        service.request("reserve", {"sku": "A", "quantity": 2, "observed_available": 3})
        before = service.snapshot()
        with self.assertRaises(ValueError):
            service.request("reserve", {"sku": "A", "quantity": 2, "observed_available": 3})
        self.assertEqual(service.snapshot(), before)
        service.request("reserve", {"sku": "A", "quantity": 1})
        self.assertEqual(service.records["stock:A"]["available"], 0)

    def test_sla_timezone_off_by_one(self):
        for offset in (-9, 0, 9):
            with self.subTest(offset=offset):
                zone = timezone(timedelta(hours=offset))
                created = datetime(2025, 1, 2, 23, 30, tzinfo=zone)
                deadline = datetime(2025, 1, 3, tzinfo=zone).timestamp()
                clock = SimClock(deadline - 1)
                service = ShippingService(clock=clock)
                payload = {"created_at": created.timestamp(), "utc_offset_hours": offset}
                response = service.request("sla_check", payload).data
                self.assertEqual(response["deadline_date"], "2025-01-03")
                self.assertFalse(response["overdue"])
                clock.advance(1)
                self.assertTrue(service.request("sla_check", payload).data["overdue"])

    def test_per_line_tax_rounding(self):
        for prices, rate in (([5, 5], 1000), ([3, 3, 3], 1700), ([99, 101], 725)):
            service = OrdersService({str(i): {"price_cents": price} for i, price in enumerate(prices)})
            response = service.request("create", {"id": "O", "customer_id": "C",
                "items": [{"sku": str(i), "quantity": 1} for i in range(len(prices))],
                "tax_rate_bps": rate}).data
            tax = (sum(prices) * rate + 5000) // 10000
            self.assertEqual(response["tax_cents"], tax)
            self.assertEqual(response["total_cents"], sum(prices) + tax)

    def test_duplicate_shipping_event(self):
        service = ShippingService()
        event = service.bus.publish("payment.captured", {"order_id": "O"})
        restored = ShippingService(bus=EventBus())
        restored.restore(service.snapshot())
        restored.bus.deliver(event, duplicate=True)
        self.assertEqual(restored.records["O"]["dispatch_count"], 1)
        self.assertEqual(len(restored.history), 1)
        restored.bus.publish("payment.captured", {"order_id": "P"})
        self.assertEqual(restored.records["P"]["dispatch_count"], 1)

    def test_refund_over_capture(self):
        service = PaymentsService()
        service.request("capture", {"order_id": "O", "amount_cents": 150, "capture_intent": "checkout"})
        service.request("refund", {"order_id": "O", "amount_cents": 70}, idempotency_key="r1")
        service.request("refund", {"order_id": "O", "amount_cents": 70}, idempotency_key="r1")
        service.request("refund", {"order_id": "O", "amount_cents": 80}, idempotency_key="r2")
        before = service.snapshot()
        with self.assertRaises(ValueError):
            service.request("refund", {"order_id": "O", "amount_cents": 1})
        self.assertEqual(service.snapshot(), before)
        self.assertEqual(service.records["O"]["refunded_cents"], 150)

    def test_pagination_skips_records(self):
        service = OrdersService({"A": {"price_cents": 100}})
        ids = [f"O-{i}" for i in range(7)]
        for order_id in reversed(ids):
            service.request("create", {"id": order_id, "customer_id": "C",
                                       "items": [{"sku": "A", "quantity": 1}]})
        for limit in (1, 2, 3, 7, 8):
            found, cursor = [], 0
            for _ in range(len(ids) + 1):
                page = service.request("list", {"cursor": cursor, "limit": limit}).data
                found.extend(row["id"] for row in page["orders"])
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            self.assertIsNone(cursor)
            self.assertEqual(found, ids)

    def test_stale_order_status_cache(self):
        world = CommerceWorld()
        world.orders.request("create", {"id": "O", "customer_id": "C",
                                       "items": [{"sku": "SKU-001", "quantity": 1}]})
        self.assertEqual(world.orders.request("get", {"id": "O"}).data["status"], "shipped")
        restored = CommerceWorld()
        restored.restore(world.snapshot())
        self.assertEqual(restored.orders.request("get", {"id": "O"}).data["status"], "shipped")
        restored.orders.request("set_status", {"id": "O", "status": "cancelled"})
        self.assertEqual(restored.orders.request("get", {"id": "O"}).data["status"], "cancelled")
