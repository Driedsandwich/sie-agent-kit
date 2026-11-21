# Shared mock services

Runtime uses only the standard library. There is no network, real clock, sleeping,
background thread, or process-global random state. `SimClock(start=0).now()` returns
simulated Unix seconds; `advance(seconds)` moves forward immediately. Checkpoints
can restore earlier times.

`FaultInjector(FaultPlan(seed=7, timeout_rate=.2, timeout_phase="after",
duplicate_rate=.1, delay_ms=(10, 50)))` makes independent deterministic decisions
for each zero-based call index. `decision(index)` inspects without consuming;
`next()` consumes. Delays advance the shared clock. Before timeouts prevent the
effect; after timeouts occur after commit and synchronous event delivery. Both
raise the same `InjectedTimeout`, intentionally leaving the client uncertain.

Subclass `MockService` and implement a **pure** `plan(operation, payload)` returning
`Change(record_id, record, data, events)`. It must validate without mutating state,
calling subscribers, or consuming randomness. A non-None `record` replaces one
record; the base assigns its next version. Omit `data` to return that versioned
record. A None `record` is a read. `events` contains `(topic, payload)` pairs.
This is a synchronous, single-threaded simulation; concurrent external callers
must serialize their calls.

```python
from agentkit.mockkit import Change, MockService

class Counter(MockService):
    def plan(self, operation, payload):
        if operation != "increment":
            raise ValueError("unknown operation")
        key = payload["id"]
        previous = self.records.get(key, {"value": 0})
        return Change(key, {"value": previous["value"] + 1})

service = Counter()
preview = service.request("increment", {"id": "A"}, dry_run=True)
assert service.records == {}
result = service.request("increment", {"id": "A"},
                         idempotency_key="intent-1", expected_version=0)
assert result.version == 1
assert service.request("increment", {}, idempotency_key="intent-1").duplicate
```

Contract details:

- Versions start at 1; expected version 0 means the record must not exist.
  Stale versions raise `StaleVersion`. Validation/staleness errors consume no fault
  decision. Reads preserve versions but successful requests enter history.
- History entries contain `time`, `operation`, `record_id`, `payload`, and the
  serialized `Response` in `result`. Records, history, responses, and snapshots
  returned to callers are detached copies. Ordinary requests only append history.
- Idempotency is scoped to `(operation, key)`. Retries return the original response
  with `duplicate=True`, ignoring the retry's payload and version precondition;
  they neither consume faults nor append history nor publish events. Keys must
  identify one logical intent. The saved response survives after-effect timeouts.
- Dry runs validate and compute the would-be response with `dry_run=True` but do
  not consume keys, faults, time, approvals, history, or events. They also preview
  approval-gated operations without issuing a ticket. Previewing an existing key
  returns its saved result with both `duplicate` and `dry_run` set.
- Set `approval_operations` or override pure `requires_approval`. A real request
  raises `ApprovalRequired(approval_id)`. `approve(id)` revalidates against the
  version at authorization request, then executes once. Repeated approvals return
  a duplicate response, including after a timeout. Stale approvals require a new
  request; they cannot overwrite later changes.
- Services publish after committing. Service-level duplicate faults duplicate
  outgoing event deliveries; bus-level faults apply at publication. The bus passes
  an `Event(id, topic, payload, time)` to subscribers in registration order, making
  a separate copy for each delivery. Consumers choose their deduplication policy.
- A callback exception propagates; it does not undo already committed services.
  The published event is in `bus.events` and can be recovered with
  `bus.deliver(Event(**saved_event))`. This is not a distributed atomic transaction
  or an automatic retry queue.
- JSON-compatible snapshots include records, history, saved responses, pending
  and completed approvals, fault plans/counters, clock, and bus event history.
  `restore` keeps existing callback wiring. For multiple services, checkpoint all
  of them together: restoring one service does not restore its peers. Subclass
  configuration must be restored separately; `CommerceWorld` handles its flags
  and catalog. JSON payloads/record values are required for JSON serialization.
