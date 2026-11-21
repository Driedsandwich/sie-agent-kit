"""Versioned service transactions with explicit, side-effect-free planning."""
from __future__ import annotations
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Mapping
from .clock import SimClock
from .events import EventBus
from .faults import FaultInjector
from .models import ApprovalRequired, Response, StaleVersion


@dataclass(frozen=True)
class Change:
    """A planned single-record write, or a read when record is None.

    Subclasses implement plan() as a pure function of payload and current state.
    The base assigns versions and publishes events after commit. data=None
    returns the newly versioned record.
    """
    record_id: str | None = None
    record: Mapping[str, Any] | None = None
    data: Mapping[str, Any] | None = None
    events: tuple[tuple[str, Mapping[str, Any]], ...] = field(default_factory=tuple)


class MockService:
    approval_operations: frozenset[str] = frozenset()

    def __init__(self, name="service", *, clock=None, bus=None, faults=None):
        self.name = name
        self.clock = clock if clock is not None else (bus.clock if bus is not None else SimClock())
        self.bus = bus if bus is not None else EventBus(self.clock)
        if self.bus.clock is not self.clock:
            raise ValueError("service and bus must share the same clock")
        self.faults = faults if faults is not None else FaultInjector()
        self._records = {}
        self._history = []
        self._responses = {}
        self._pending = {}
        self._approved = {}
        self._next_approval = 1

    @property
    def records(self):
        return deepcopy(self._records)

    @property
    def history(self):
        return deepcopy(self._history)

    def plan(self, operation: str, payload: Mapping[str, Any]) -> Change:
        """Validate and describe an operation without mutating any state."""
        raise NotImplementedError(operation)

    def requires_approval(self, operation, payload):
        return operation in self.approval_operations

    def request(self, operation, payload, *, idempotency_key=None,
                expected_version=None, dry_run=False) -> Response:
        return self._request(operation, payload, idempotency_key=idempotency_key,
                             expected_version=expected_version, dry_run=dry_run)

    def _request(self, operation, payload, *, idempotency_key=None,
                 expected_version=None, dry_run=False, approval_id=None):
        if not isinstance(operation, str) or not isinstance(payload, Mapping):
            raise ValueError("operation must be a string and payload a mapping")
        if idempotency_key is not None and not isinstance(idempotency_key, str):
            raise ValueError("idempotency_key must be a string")
        payload = deepcopy(dict(payload))
        saved = self._responses.get(operation, {}).get(idempotency_key)
        if idempotency_key is not None and saved is not None:
            return replace(deepcopy(saved), duplicate=True, dry_run=dry_run)

        change = self.plan(operation, payload)
        current = self._records.get(change.record_id)
        version = current["version"] if current is not None else 0
        if expected_version is not None and expected_version != version:
            raise StaleVersion(f"{change.record_id}: expected {expected_version}, found {version}")
        record = None
        if change.record is not None:
            if change.record_id is None:
                raise ValueError("writes require a record id")
            record = deepcopy(dict(change.record))
            record["version"] = version + 1
        response = Response(
            ok=True, data=deepcopy(change.data if change.data is not None else (record or {})),
            version=version + 1 if record is not None else (version if current else None),
            dry_run=dry_run,
        )
        # Previewing an approval-gated request creates no pending ticket.
        if dry_run:
            return response
        if approval_id is None and self.requires_approval(operation, payload):
            if idempotency_key is not None:
                for ticket, pending in self._pending.items():
                    if (pending["operation"], pending["idempotency_key"]) == (operation, idempotency_key):
                        raise ApprovalRequired(ticket)
            ticket = f"{self.name}-approval-{self._next_approval:06d}"
            self._next_approval += 1
            self._pending[ticket] = {"operation": operation, "payload": payload,
                                     "idempotency_key": idempotency_key,
                                     "expected_version": version}
            raise ApprovalRequired(ticket)

        fault = self.faults.next()
        fault.before(self.clock)
        if record is not None:
            self._records[change.record_id] = record
        self._history.append({"time": self.clock.now(), "operation": operation,
                              "record_id": change.record_id, "payload": deepcopy(payload),
                              "result": asdict(response)})
        if idempotency_key is not None:
            self._responses.setdefault(operation, {})[idempotency_key] = deepcopy(response)
        if approval_id is not None:
            self._approved[approval_id] = deepcopy(response)
            del self._pending[approval_id]
        for topic, event_payload in change.events:
            self.bus.publish(topic, event_payload, duplicate=fault.duplicate)
        fault.after()
        return deepcopy(response)

    def approve(self, approval_id: str) -> Response:
        if approval_id in self._approved:
            return replace(deepcopy(self._approved[approval_id]), duplicate=True)
        if approval_id not in self._pending:
            raise ValueError(f"unknown approval: {approval_id}")
        return self._request(**deepcopy(self._pending[approval_id]), approval_id=approval_id)

    def snapshot(self) -> dict:
        """JSON-compatible state; callback wiring survives restore.

        Includes the shared clock/bus, not peer services. Snapshot all peers
        together (as CommerceWorld does) for a whole-world checkpoint.
        """
        return deepcopy({
            "records": self._records, "history": self._history,
            "responses": {op: {key: asdict(value) for key, value in entries.items()}
                          for op, entries in self._responses.items()},
            "pending": self._pending,
            "approved": {key: asdict(value) for key, value in self._approved.items()},
            "next_approval": self._next_approval, "clock": self.clock.snapshot(),
            "faults": self.faults.snapshot(), "bus": self.bus.snapshot(),
        })

    def restore(self, snapshot: Mapping[str, Any]) -> None:
        state = deepcopy(snapshot)
        self._records = state["records"]
        self._history = state["history"]
        self._responses = {op: {key: Response(**value) for key, value in entries.items()}
                           for op, entries in state["responses"].items()}
        self._pending = state["pending"]
        self._approved = {key: Response(**value) for key, value in state["approved"].items()}
        self._next_approval = state["next_approval"]
        self.clock.restore(state["clock"])
        self.faults.restore(state["faults"])
        self.bus.restore(state["bus"])
