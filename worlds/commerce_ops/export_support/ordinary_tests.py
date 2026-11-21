"""Basic service operations and persistence."""
import json
from pathlib import Path
import unittest

from commerce_ops import CommerceWorld
from commerce_ops.orders import OrdersService
from commerce_ops.payments import PaymentsService
from commerce_ops.shipping import ShippingService


class ServiceTests(unittest.TestCase):
    def test_create_and_read(self):
        service = OrdersService({"A": {"price_cents": 100}})
        response = service.request("create", {"id": "O-1", "customer_id": "C-1",
                                             "items": [{"sku": "A", "quantity": 2}]})
        self.assertEqual(response.data["total_cents"], 220)
        self.assertEqual(service.request("get", {"id": "O-1"}).data["status"], "pending")
        self.assertEqual(len(service.request("list", {}).data["orders"]), 1)

    def test_inventory(self):
        service = OrdersService({"A": {"price_cents": 100}})
        service.request("stock", {"sku": "A", "available": 5})
        service.request("reserve", {"sku": "A", "quantity": 2})
        self.assertEqual(service.records["stock:A"]["available"], 3)
        with self.assertRaises(ValueError):
            service.request("reserve", {"sku": "A", "quantity": 0})

    def test_payment(self):
        service = PaymentsService()
        service.request("capture", {"order_id": "O-1", "amount_cents": 200,
                                    "capture_intent": "checkout:O-1"})
        service.request("refund", {"order_id": "O-1", "amount_cents": 50})
        result = service.request("get", {"order_id": "O-1"}).data
        self.assertEqual(result["captured_cents"], 200)
        self.assertEqual(result["refunded_cents"], 50)

    def test_dispatch(self):
        service = ShippingService()
        service.request("dispatch", {"order_id": "O-1"})
        self.assertEqual(service.request("get", {"order_id": "O-1"}).data["dispatch_count"], 1)

    def test_checkout(self):
        world = CommerceWorld()
        world.orders.request("create", {"id": "O-1", "customer_id": "C-1",
                                        "items": [{"sku": "SKU-001", "quantity": 1}]})
        self.assertEqual(world.payments.records["O-1"]["captured_cents"], 110)
        self.assertEqual(world.shipping.records["O-1"]["dispatch_count"], 1)

    def test_snapshot(self):
        path = Path(__file__).resolve().parents[1] / "data" / "snapshot.json"
        snapshot = json.loads(path.read_text())
        world = CommerceWorld()
        world.restore(snapshot)
        self.assertEqual(json.loads(json.dumps(world.snapshot())), snapshot)
        self.assertEqual(len(world.catalog), 3)
        self.assertGreater(len(world.customers), 0)


if __name__ == "__main__":
    unittest.main()
