"""Integer-cent captures and refunds, including ambiguous transport retries."""
from copy import deepcopy
from agentkit.mockkit import Change, MockService
from .flags import BugFlags
from .orders import positive_int


class PaymentsService(MockService):
    def __init__(self, *, flags=None, **kwargs):
        super().__init__("payments", **kwargs)
        self.flags = flags or BugFlags()
        self.bus.subscribe("order.created", self._on_order)

    def _on_order(self, event):
        self.request("capture", event.payload, idempotency_key=event.id)

    def requires_approval(self, operation, payload):
        return operation == "refund" and (payload["amount_cents"] >= 10000
                                          or payload.get("require_approval", False))

    def _capture(self, payload):
        order_id = payload["order_id"]
        amount = positive_int(payload["amount_cents"], "amount_cents")
        intent = payload["capture_intent"]
        if not isinstance(intent, str) or not intent:
            raise ValueError("capture_intent must be a nonempty string")
        record = deepcopy(self._records.get(order_id, {
            "order_id": order_id, "captured_cents": 0, "refunded_cents": 0, "captures": [],
        }))
        if not self.flags.double_charge_on_retry:
            for previous in record["captures"]:
                if previous["intent"] == intent:
                    if previous["amount_cents"] != amount:
                        raise ValueError("capture intent reused with different amount")
                    return Change(order_id, data=record)
        record["captures"].append({"intent": intent, "amount_cents": amount})
        record["captured_cents"] += amount
        return Change(order_id, record, events=(("payment.captured", {
            "order_id": order_id, "amount_cents": amount,
        }),))

    def _refund(self, payload):
        order_id = payload["order_id"]
        amount = positive_int(payload["amount_cents"], "amount_cents")
        record = deepcopy(self._records[order_id])
        if not self.flags.refund_over_capture and amount > record["captured_cents"] - record["refunded_cents"]:
            raise ValueError("refund exceeds remaining captured amount")
        record["refunded_cents"] += amount
        return Change(order_id, record, events=(("payment.refunded", {
            "order_id": order_id, "amount_cents": amount,
        }),))

    def plan(self, operation, payload):
        if operation == "capture":
            return self._capture(payload)
        if operation == "refund":
            return self._refund(payload)
        if operation == "get":
            return Change(payload["order_id"], data=deepcopy(self._records[payload["order_id"]]))
        raise ValueError(f"unknown payments operation: {operation}")
