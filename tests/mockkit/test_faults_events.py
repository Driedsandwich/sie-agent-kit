import pytest
from agentkit.mockkit import Event, EventBus, FaultInjector, FaultPlan, InjectedTimeout, SimClock


def test_clock_is_manual_and_restorable():
    clock = SimClock(100)
    assert clock.now() == 100
    clock.advance(86400)
    assert clock.now() == 86500
    clock.restore(10)
    assert clock.now() == 10


@pytest.mark.parametrize("seconds", [-1, float("nan"), float("inf")])
def test_invalid_clock_advances(seconds):
    clock = SimClock()
    with pytest.raises(ValueError):
        clock.advance(seconds)
    assert clock.now() == 0


def test_faults_are_seeded_per_call_index():
    plan = FaultPlan(seed=7, timeout_rate=.5, duplicate_rate=.5, delay_ms=(10, 90))
    first, second = FaultInjector(plan), FaultInjector(plan)
    decisions = [first.next() for _ in range(100)]
    assert decisions == [second.next() for _ in range(100)]
    assert decisions[45] == first.decision(45)
    assert first.call_index == 100  # looking up a decision does not consume it
    assert len(set(decisions)) > 1
    assert decisions != [FaultInjector(FaultPlan(seed=8)).decision(i) for i in range(100)]


@pytest.mark.parametrize("kwargs", [
    {"timeout_rate": -1}, {"duplicate_rate": 2}, {"timeout_rate": float("nan")},
    {"delay_ms": (2, 1)}, {"delay_ms": (-1, 2)}, {"delay_ms": (.1, 2)},
    {"timeout_phase": "during"},
])
def test_invalid_fault_plan(kwargs):
    with pytest.raises(ValueError):
        FaultPlan(**kwargs)


def test_bus_duplicate_delivery_identity_and_isolation():
    bus = EventBus(faults=FaultInjector(FaultPlan(duplicate_rate=1, delay_ms=(5, 5))))
    received = []
    bus.subscribe("topic", lambda event: event.payload.update(value=999))
    bus.subscribe("topic", received.append)
    event = bus.publish("topic", {"value": 1})
    assert received == [event, event]
    assert received[0] is not received[1]
    assert event.payload == {"value": 1}
    assert bus.clock.now() == .005
    assert len(bus.events) == 1
    saved = bus.snapshot()
    bus.publish("topic", {})
    bus.restore(saved)
    assert bus.snapshot() == saved
    bus.events.clear()
    assert len(bus.events) == 1


@pytest.mark.parametrize("phase,deliveries", [("before", 0), ("after", 1)])
def test_bus_timeout_effect_boundary(phase, deliveries):
    bus = EventBus(faults=FaultInjector(FaultPlan(timeout_rate=1, timeout_phase=phase)))
    received = []
    bus.subscribe("topic", received.append)
    with pytest.raises(InjectedTimeout):
        bus.publish("topic", {})
    assert len(received) == len(bus.events) == deliveries


def test_callback_failure_can_be_recovered_by_redelivery():
    bus = EventBus()
    received = []
    fail = [True]

    def callback(event):
        if fail[0]:
            raise RuntimeError("consumer unavailable")
        received.append(event)

    bus.subscribe("topic", callback)
    with pytest.raises(RuntimeError):
        bus.publish("topic", {"value": 2})
    fail[0] = False
    event = Event(**bus.events[0])
    bus.deliver(event)
    assert received == [event]
