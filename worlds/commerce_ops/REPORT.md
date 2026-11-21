# Implementation report

Implemented the shared deterministic mock-service kit and a commerce world with
orders, payments, shipping, seeded data across four simulated days, eight bug
flags, executable reproductions, synthetic incident evidence, ground-truth fix
guidance, and three replayable Scenario-shaped JSON fixtures.

The kit includes versioned records, append-only history, isolated dry runs,
operation-scoped idempotency, stale-version rejection, one-time approvals,
checkpoint restore, a synchronous event bus, and seeded delay, duplicate-delivery,
and before/after-effect timeout faults. Existing public names are preserved.

Validation: **101 passed, 8 xfailed** for the complete pytest suite. Each expected
failure is an intentional enabled-bug invariant, marked strict; all fixed
variants pass. Additional passing tests verify all eight result flips, scenario
business-goal flips, refund regressions, checkpoint replay, and dry-run isolation
over 1,680 seeded random requests. The test run used an already installed local
pytest environment with plugin autoload and cache writes disabled; no download
or network access was needed.

Two ordinary `json.dumps(generate(7))` calls produced identical 171,779-byte
outputs with SHA-256:

`75dfd5fbfc6dc5de27ea696d7c8ef3679d1973f6112c5450e93f6860cc69f4b4`

| Flag | Symptom | Root cause |
| --- | --- | --- |
| `double_charge_on_retry` | Ambiguous retry captures twice | `payments.py:PaymentsService._capture` omits intent-token deduplication |
| `stock_reservation_race` | Two reservations oversell the last unit | `orders.py:OrdersService._reserve` trusts stale observed stock |
| `sla_timezone_off_by_one` | SLA alert fires a local day early | `shipping.py:ShippingService._sla_check` mixes UTC and local dates |
| `per_line_tax_rounding` | Invoice tax is one cent too high | `orders.py:OrdersService._tax` rounds individual lines |
| `duplicate_shipping_event` | Payment redelivery dispatches twice | `shipping.py:ShippingService._on_payment` omits the event idempotency key |
| `refund_over_capture` | Cumulative refunds exceed the capture | `payments.py:PaymentsService._refund` skips the remaining-balance check |
| `pagination_skips_records` | Export omits a boundary order | `orders.py:OrdersService._list_orders` advances the cursor one extra position |
| `stale_order_status_cache` | Shipped order still reads pending | `orders.py:OrdersService._set_status` leaves cached status unchanged |

Only the four authorized directory trees were changed. The output artifact mirrors
those same trees and is an overlay for the supplied repository. Runtime uses only
the standard library; no absolute home-directory paths occur in delivered files.
The shared scenario loader remains its existing stub outside the authorized edit
scope; scenario tests construct the supplied dataclasses directly.
