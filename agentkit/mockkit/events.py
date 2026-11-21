"""Synchronous event delivery in subscription order, with stable event IDs."""
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any, Callable, Mapping
from .clock import SimClock
from .faults import FaultInjector


@dataclass(frozen=True)
class Event:
    id: str
    topic: str
    payload: Mapping[str, Any]
    time: float


class EventBus:
    def __init__(self, clock=None, faults=None):
        self.clock = clock if clock is not None else SimClock()
        self.faults = faults if faults is not None else FaultInjector()
        self._subscribers: dict[str, list[Callable[[Event], None]]] = {}
        self._events: list[dict] = []
        self._next_id = 1

    @property
    def events(self):
        return deepcopy(self._events)

    def subscribe(self, topic: str, callback: Callable[[Event], None]):
        self._subscribers.setdefault(topic, []).append(callback)

    def publish(self, topic: str, payload: Mapping[str, Any], *, duplicate=False) -> Event:
        fault = self.faults.next()
        fault.before(self.clock)
        event = Event(f"event-{self._next_id:06d}", topic, deepcopy(payload), self.clock.now())
        self._next_id += 1
        self._events.append(asdict(event))
        self.deliver(event, duplicate=duplicate or fault.duplicate)
        fault.after()
        return deepcopy(event)

    def deliver(self, event: Event, *, duplicate=False):
        """Redeliver preserving identity. Callback errors propagate without rollback.

        Already completed callbacks remain committed; idempotent consumers can
        recover when callers redeliver the saved event.
        """
        for _ in range(2 if duplicate else 1):
            for callback in tuple(self._subscribers.get(event.topic, ())):
                callback(deepcopy(event))

    def snapshot(self):
        return deepcopy({"events": self._events, "next_id": self._next_id,
                         "clock": self.clock.snapshot(), "faults": self.faults.snapshot()})

    def restore(self, snapshot):
        state = deepcopy(snapshot)
        self._events = state["events"]
        self._next_id = state["next_id"]
        self.clock.restore(state["clock"])
        self.faults.restore(state["faults"])
