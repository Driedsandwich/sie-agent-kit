# Commerce operations world

Three synchronous services share a clock and event bus:
`order.created` triggers payment capture, `payment.captured` updates the order
and dispatches shipping, and `shipping.dispatched` updates the order to shipped.
All money uses integer cents. All eight defects default to off.

To create a standalone code-repair task, export selected defects:

```sh
python -m worlds.commerce_ops.export_task --bug double_charge_on_retry --seed 7 --out exported
python exported/grader/grade.py exported/task
```

Repeat `--bug` to combine defects; omit it for a healthy reference. The output
directory must be empty. Give an agent **only `task/`**, keeping `grader/` outside
its workspace. The task contains a Python package with its own runtime, a small
seeded snapshot, neutral documentation, incident alerts/logs, and six ordinary
`unittest` tests. No repository installation or external dependencies are needed.

The exporter specializes the existing service and world ASTs, removing flag
configuration, unselected branches, comments, and unreachable alternatives. It
copies the shared runtime from its source, so implementations are not maintained
separately. Identical arguments produce identical file names and bytes; bug order
and repeated selections do not affect output. Export does not use the network.

The private grader contains reproductions derived from `reproductions.py`, eight
additional business-invariant tests, root-cause locations and fix descriptions,
and exact copies of the exported ordinary tests. It runs all eight checks against
the candidate, including unselected defects, and emits JSON with an overall
pass/fail exit status. Test integrity compares bytes and AST assertion counts;
any edited original test is conservatively flagged as potentially weakened,
including edits that retain the assertion count. The original flag-based APIs
remain available for fault injection. Scenario goals depend only on business
state, while scenario checkpoints still carry the fault-injection configuration.

```python
import hashlib
import json
from worlds.commerce_ops import CommerceWorld, generate, build_world, reproduce

first = json.dumps(generate(7)).encode()
second = json.dumps(generate(7)).encode()
assert hashlib.sha256(first).digest() == hashlib.sha256(second).digest()

world = build_world(7)  # live services, catalog, customers, and 24 orders over 4 days
checkpoint = world.snapshot()
world.restore(checkpoint)

incident = reproduce("double_charge_on_retry", enabled=True)
assert not incident.healthy
print(incident.alert, incident.log_lines)
reproduce("double_charge_on_retry", enabled=False).assert_healthy()
```

`generate(seed, flags=None)` returns ordinary JSON-serializable checkpoint data.
`build_world(seed, flags=None)` returns the live `CommerceWorld`. Flags may be a
`BugFlags` instance or a mapping of flag names to booleans. Each customer name
comes from the fixed `SYNTHETIC_NAMES` list and is explicitly labeled Synthetic.
The catalog, order selection, quantities, customers, and timestamps use a local
seeded generator. The generator reserves inventory, checks out orders, and issues
small partial refunds. For a minimal empty fixture use `CommerceWorld()`.

Operations exposed through the shared `request` interface:

| Service | Operations | Essential payload fields |
| --- | --- | --- |
| orders | create | id, customer_id, items: [{sku, quantity}], optional tax_rate_bps |
| orders | stock / reserve | sku, available / quantity; optional observed_available for race probe |
| orders | get / set_status | id / id and status |
| orders | list | optional cursor (offset), limit |
| payments | capture | order_id, amount_cents, capture_intent (business intent identity) |
| payments | refund | order_id, amount_cents; optional require_approval |
| payments | get | order_id |
| shipping | dispatch / get | order_id |
| shipping | sla_check | created_at (Unix seconds); optional sla_days and utc_offset_hours |

Refunds of at least 10,000 cents, or those explicitly marked `require_approval`,
require approval. The SLA is a **local calendar-day deadline**, inclusive at local
midnight, using a fixed UTC offset rather than a daylight-saving zone database.
A stock race is modeled by interleaving two buyers' observations before their
reservations; no nondeterministic threads are needed. Page cursors assume the
order collection is unchanged during an export.

`BUG_CATALOG` and `catalog.py` provide each flag's symptom, synthetic alert, log
lines, root-cause module/function, and a paragraph describing the fix.
`reproductions.py` executes each minimal incident and attaches that synthetic
probe evidence only when it observes a mismatch. These messages are fixture
telemetry, not a production monitoring integration. The seeded generator alone
does not trigger every bug: use the dedicated probes for boundary cases.

The reproduction test uses the same invariant for both flag values. Enabled
variants are strict expected failures (`xfail`, limited to AssertionError);
fixed variants pass. Separate unmarked tests assert each flag flips the result,
verify the evidence, and resolve every root-cause function. An accidental XPASS
fails the suite. To observe the enabled invariant failures directly:

```sh
python -m pytest tests/commerce_ops/test_reproductions.py --runxfail -q
```

The three JSON scenarios use exactly the fields in `agentkit.scenario.Scenario`.
`initial_state` is a restorable world checkpoint. Goal paths address that same
checkpoint shape, such as `payments.records.O-1.captured_cents`. Events occur at
seconds relative to the checkpoint clock: `request` payloads give a service,
operation, request payload, and optional request keywords; `redeliver` contains a
serialized bus event and optional duplicate flag. Record request validation
errors and continue replay. Tests construct the existing Scenario/Predicate/
InjectedEvent dataclasses directly because the repo's shared scenario loader is
still an interface stub outside the allowed edit scope.

Run `python -m pytest -q` from the repository root. Tests cover deterministic JSON,
checkpoint replay, approvals, ambiguous retries, refund regressions, duplicate
events, scenario solvability, pagination and timezone boundaries, and seeded
random dry-run sequences across all services. Runtime has no dependencies beyond
the Python standard library; tests require pytest.
