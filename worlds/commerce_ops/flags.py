"""Explicit, independently switchable defects. All flags default to fixed."""
from dataclasses import dataclass


@dataclass(frozen=True)
class BugFlags:
    double_charge_on_retry: bool = False
    stock_reservation_race: bool = False
    sla_timezone_off_by_one: bool = False
    per_line_tax_rounding: bool = False
    duplicate_shipping_event: bool = False
    refund_over_capture: bool = False
    pagination_skips_records: bool = False
    stale_order_status_cache: bool = False

    def __post_init__(self):
        if any(type(value) is not bool for value in vars(self).values()):
            raise ValueError("bug flags must be booleans")
