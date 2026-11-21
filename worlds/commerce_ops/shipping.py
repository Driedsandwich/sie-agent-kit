"""Shipment consumer and calendar-day SLA checks in a fixed local timezone."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import math
from agentkit.mockkit import Change, MockService
from .flags import BugFlags
from .orders import positive_int


class ShippingService(MockService):
    def __init__(self, *, flags=None, **kwargs):
        super().__init__("shipping", **kwargs)
        self.flags = flags or BugFlags()
        self.bus.subscribe("payment.captured", self._on_payment)

    def _on_payment(self, event):
        key = None if self.flags.duplicate_shipping_event else event.id
        self.request("dispatch", event.payload, idempotency_key=key)

    def _sla_check(self, payload):
        created_at = float(payload["created_at"])
        offset = payload.get("utc_offset_hours", 9)
        if not math.isfinite(created_at) or type(offset) is not int or not -23 <= offset <= 23:
            raise ValueError("invalid SLA timestamp or offset")
        days = positive_int(payload.get("sla_days", 1), "sla_days")
        local = timezone(timedelta(hours=offset))
        start_zone = timezone.utc if self.flags.sla_timezone_off_by_one else local
        deadline = datetime.fromtimestamp(created_at, start_zone).date() + timedelta(days=days)
        today = datetime.fromtimestamp(self.clock.now(), local).date()
        return Change(data={"overdue": today >= deadline, "deadline_date": deadline.isoformat()})

    def plan(self, operation, payload):
        if operation == "sla_check":
            return self._sla_check(payload)
        if operation == "dispatch":
            order_id = payload["order_id"]
            record = deepcopy(self._records.get(order_id, {
                "order_id": order_id, "dispatch_count": 0,
            }))
            record["dispatch_count"] += 1
            record["dispatched_at"] = self.clock.now()
            return Change(order_id, record, events=(("shipping.dispatched", {"order_id": order_id}),))
        if operation == "get":
            return Change(payload["order_id"], data=deepcopy(self._records[payload["order_id"]]))
        raise ValueError(f"unknown shipping operation: {operation}")
