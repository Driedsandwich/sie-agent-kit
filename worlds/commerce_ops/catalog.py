"""Synthetic incident evidence and ground truth, keyed by the exact feature flag."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Bug:
    flag: str
    symptom: str
    module: str
    function: str
    alert: str
    log_lines: tuple[str, ...]
    fix: str


BUG_CATALOG = (
    Bug("double_charge_on_retry", "Retry doubles a captured payment",
        "worlds.commerce_ops.payments", "PaymentsService._capture",
        "PAYMENT_DUPLICATE_CAPTURE: checkout retry captured the same intent twice",
        ("WARN payments timeout phase=after order=O-1", "ERROR payments intent=checkout:O-1 captured_cents=200 expected_cents=100"),
        "Deduplicate captures by the durable checkout intent token before appending a capture. Store the token and amount atomically with the capture, reject reuse with a different amount, and return the previous result on retry. Preserve independent refund idempotency and validate remaining refundable funds."),
    Bug("stock_reservation_race", "Two buyers reserve the last item",
        "worlds.commerce_ops.orders", "OrdersService._reserve",
        "INVENTORY_NEGATIVE: available stock fell below zero",
        ("INFO orders reservation=A observed_available=1", "ERROR orders reservation=B observed_available=1 actual_available=-1"),
        "Check the current stock and decrement it in the same transaction instead of trusting a caller's earlier observation. In this synchronous world the planner and commit execute together; a concurrent implementation must also lock the record or use compare-and-swap on its version. Reject the second reservation when stock is exhausted."),
    Bug("sla_timezone_off_by_one", "Shipment alerted one local calendar day early",
        "worlds.commerce_ops.shipping", "ShippingService._sla_check",
        "SHIPPING_SLA_EARLY: calendar deadline disagrees with customer timezone",
        ("INFO shipping created_at=2025-01-01T23:30:00Z utc_offset_hours=9", "ERROR shipping overdue=true local_date=2025-01-02 expected_deadline=2025-01-03"),
        "Convert both the creation instant and the current instant to the same configured local timezone before comparing calendar dates. Add SLA days to the local creation date, with the deadline inclusive at local midnight. Keep the clock in UTC and test both positive and negative offsets across midnight."),
    Bug("per_line_tax_rounding", "Invoice tax differs from the total-rounding contract",
        "worlds.commerce_ops.orders", "OrdersService._tax",
        "TAX_RECONCILIATION: invoice tax does not match total rounding",
        ("INFO orders line_subtotals_cents=5,5 tax_rate_bps=1000", "ERROR orders tax_cents=2 expected_tax_cents=1"),
        "Sum taxable line subtotals in integer cents, apply the invoice tax rate once, and round half-up once at the invoice boundary. Retain exact integer arithmetic rather than introducing floating-point money. Add cases where small fractional line taxes accumulate across multiple lines."),
    Bug("duplicate_shipping_event", "Redelivery creates a second dispatch",
        "worlds.commerce_ops.shipping", "ShippingService._on_payment",
        "SHIPPING_DUPLICATE_DISPATCH: one payment event produced two dispatches",
        ("WARN bus topic=payment.captured event_id=event-000001 deliveries=2", "ERROR shipping order=O-1 dispatch_count=2 expected=1"),
        "Pass the stable payment event ID as the dispatch idempotency key. Persist the response with the shipment update so redelivery after a timeout returns the original response without another label or shipment event. Preserve event identity across delivery attempts and restore deduplication state from snapshots."),
    Bug("refund_over_capture", "Cumulative refunds exceed captured funds",
        "worlds.commerce_ops.payments", "PaymentsService._refund",
        "REFUND_OVER_CAPTURE: refunded funds exceed the capture",
        ("INFO payments order=O-1 captured_cents=100 refunded_cents=60", "ERROR payments refund_cents=60 cumulative_refunded_cents=120"),
        "Validate each refund against captured cents minus previously refunded cents, using the latest payment version. Reject over-refunds before writing records or emitting events. Revalidate after approval to prevent stale authorizations, and keep retry idempotency scoped to the refund operation."),
    Bug("pagination_skips_records", "Paged order export omits a boundary record",
        "worlds.commerce_ops.orders", "OrdersService._list_orders",
        "ORDER_EXPORT_GAP: paged export contains fewer orders than storage",
        ("INFO orders cursor=0 limit=2 next_cursor=3", "ERROR orders exported=2 stored=3 missing=O-3"),
        "Use the exclusive end offset of the current page as the next cursor without adding another position. Return no cursor only when the page reaches the end. Preserve stable order-ID sorting and test small page sizes, exact page boundaries, and a final partial page."),
    Bug("stale_order_status_cache", "Order API reports pending after shipment",
        "worlds.commerce_ops.orders", "OrdersService._set_status",
        "ORDER_STATUS_STALE: read model disagrees with committed shipment status",
        ("INFO orders order=O-1 committed_status=shipped", "ERROR orders order=O-1 cached_status=pending"),
        "Update or invalidate the cached status atomically with every authoritative status transition. Keep event handlers idempotent so an old redelivered event cannot regress the order. Verify the normal payment-to-shipment flow and snapshot restoration through the public read operation."),
)
BUGS = {bug.flag: bug for bug in BUG_CATALOG}
