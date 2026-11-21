"""Orders, inventory reservations, pricing, and the order-status read model."""
from copy import deepcopy
from agentkit.mockkit import Change, MockService
from .flags import BugFlags


def positive_int(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


class OrdersService(MockService):
    def __init__(self, catalog, *, flags=None, **kwargs):
        super().__init__("orders", **kwargs)
        self.catalog = deepcopy(catalog)
        self.flags = flags or BugFlags()
        self.bus.subscribe("payment.captured", self._on_paid)
        self.bus.subscribe("shipping.dispatched", self._on_shipped)

    def _on_paid(self, event):
        if event.payload["order_id"] in self._records:
            self.request("set_status", {"id": event.payload["order_id"], "status": "paid"},
                         idempotency_key=event.id)

    def _on_shipped(self, event):
        if event.payload["order_id"] in self._records:
            self.request("set_status", {"id": event.payload["order_id"], "status": "shipped"},
                         idempotency_key=event.id)

    def _tax(self, lines, rate_bps):
        # Integer cents and half-up rounding; the contract rounds the invoice total.
        amounts = [line["unit_price_cents"] * line["quantity"] for line in lines]
        if self.flags.per_line_tax_rounding:
            return sum((amount * rate_bps + 5000) // 10000 for amount in amounts)
        return (sum(amounts) * rate_bps + 5000) // 10000

    def _create(self, payload):
        order_id = payload["id"]
        if not isinstance(order_id, str) or not order_id or order_id.startswith("stock:"):
            raise ValueError("invalid order id")
        if order_id in self._records:
            raise ValueError("order already exists")
        if not payload["items"]:
            raise ValueError("order must contain items")
        lines = []
        for item in payload["items"]:
            product = self.catalog[item["sku"]]
            lines.append({"sku": item["sku"], "quantity": positive_int(item["quantity"], "quantity"),
                          "unit_price_cents": positive_int(product["price_cents"], "price")})
        rate = payload.get("tax_rate_bps", 1000)
        if type(rate) is not int or not 0 <= rate <= 10000:
            raise ValueError("invalid tax rate")
        subtotal = sum(line["unit_price_cents"] * line["quantity"] for line in lines)
        tax = self._tax(lines, rate)
        record = {"id": order_id, "kind": "order", "customer_id": payload["customer_id"],
                  "items": lines, "subtotal_cents": subtotal, "tax_cents": tax,
                  "total_cents": subtotal + tax, "status": "pending", "cached_status": "pending",
                  "created_at": self.clock.now()}
        return Change(order_id, record, events=(("order.created", {
            "order_id": order_id, "amount_cents": record["total_cents"],
            "capture_intent": f"checkout:{order_id}",
        }),))

    def _reserve(self, payload):
        record_id = f"stock:{payload['sku']}"
        stock = deepcopy(self._records[record_id])
        quantity = positive_int(payload["quantity"], "quantity")
        available = (payload.get("observed_available", stock["available"])
                     if self.flags.stock_reservation_race else stock["available"])
        if type(available) is not int or available < quantity:
            raise ValueError("insufficient stock")
        stock["available"] -= quantity
        return Change(record_id, stock)

    def _list_orders(self, payload):
        cursor = payload.get("cursor", 0)
        limit = positive_int(payload.get("limit", 20), "limit")
        if type(cursor) is not int or cursor < 0:
            raise ValueError("invalid cursor")
        orders = sorted((row for row in self._records.values() if row["kind"] == "order"),
                        key=lambda row: row["id"])
        page = orders[cursor:cursor + limit]
        next_cursor = cursor + limit
        if self.flags.pagination_skips_records:
            next_cursor += 1
        return Change(data={"orders": deepcopy(page),
                            "next_cursor": next_cursor if cursor + limit < len(orders) else None})

    def _set_status(self, payload):
        record = deepcopy(self._records[payload["id"]])
        if record["kind"] != "order" or payload["status"] not in {"pending", "paid", "shipped", "cancelled"}:
            raise ValueError("invalid order status")
        record["status"] = payload["status"]
        if not self.flags.stale_order_status_cache:
            record["cached_status"] = payload["status"]
        return Change(payload["id"], record)

    def plan(self, operation, payload):
        if operation == "create":
            return self._create(payload)
        if operation == "reserve":
            return self._reserve(payload)
        if operation == "list":
            return self._list_orders(payload)
        if operation == "set_status":
            return self._set_status(payload)
        if operation == "stock":
            available = payload["available"]
            if type(available) is not int or available < 0 or payload["sku"] not in self.catalog:
                raise ValueError("invalid stock")
            record_id = f"stock:{payload['sku']}"
            return Change(record_id, {"kind": "stock", "sku": payload["sku"], "available": available})
        if operation == "get":
            record = deepcopy(self._records[payload["id"]])
            if record["kind"] == "order":
                record["status"] = record["cached_status"]
            return Change(payload["id"], data=record)
        raise ValueError(f"unknown orders operation: {operation}")
