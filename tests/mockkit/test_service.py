from copy import deepcopy
import json
import random

import pytest

from agentkit.mockkit import (
    ApprovalRequired, Change, EventBus, FaultInjector, FaultPlan, InjectedTimeout,
    MockService, SimClock, StaleVersion,
)


class Counter(MockService):
    approval_operations = frozenset({"authorized_add"})

    def plan(self, operation, payload):
        if operation not in {"add", "authorized_add", "get"}:
            raise ValueError("unknown operation")
        key = payload["id"]
        record = deepcopy(self._records.get(key, {"count": 0}))
        if operation == "get":
            return Change(key, data=record)
        amount = payload.get("amount", 1)
        if type(amount) is not int or amount < 0:
            raise ValueError("invalid amount")
        record["count"] += amount
        return Change(key, record, events=(("counter.changed", {"id": key}),))


def test_versions_history_and_detached_results():
    service = Counter(clock=SimClock(10))
    payload = {"id": "A", "amount": 2}
    response = service.request("add", payload, expected_version=0)
    assert response.version == response.data["version"] == 1
    assert service.history == [{"time": 10, "operation": "add", "record_id": "A",
                                "payload": payload, "result": {
                                    "ok": True, "data": {"count": 2, "version": 1},
                                    "version": 1, "duplicate": False, "dry_run": False}}]
    before = service.snapshot()
    with pytest.raises(StaleVersion):
        service.request("add", payload, expected_version=0)
    assert service.snapshot() == before
    response.data["count"] = 99
    payload["amount"] = 99
    service.records["A"]["count"] = 99
    service.history.clear()
    assert service.snapshot() == before
    assert service.request("add", {"id": "A"}, expected_version=1).version == 2
    assert len(service.history) == 2


def test_idempotency_is_scoped_to_operation_and_returns_original_response():
    service = Counter()
    first = service.request("add", {"id": "A"}, idempotency_key="key")
    before = service.snapshot()
    duplicate = service.request("add", {"id": "B", "amount": 100},
                                idempotency_key="key", expected_version=999)
    assert duplicate.duplicate and duplicate.data == first.data
    assert service.snapshot() == before
    duplicate.data["count"] = 99
    assert service.request("add", {}, idempotency_key="key").data["count"] == 1
    other = service.request("get", {"id": "A"}, idempotency_key="key")
    assert not other.duplicate


@pytest.mark.parametrize("phase,effects", [("before", 0), ("after", 1)])
def test_timeouts_and_safe_retry(phase, effects):
    service = Counter(faults=FaultInjector(FaultPlan(timeout_rate=1, timeout_phase=phase)))
    with pytest.raises(InjectedTimeout):
        service.request("add", {"id": "A"}, idempotency_key="retry")
    assert len(service.history) == effects
    assert len(service.bus.events) == effects
    assert bool(service.records) == bool(effects)
    service.faults = FaultInjector()
    result = service.request("add", {"id": "A"}, idempotency_key="retry")
    assert result.duplicate == bool(effects)
    assert service.records["A"]["count"] == 1
    assert len(service.history) == 1


def test_approval_executes_once_and_survives_snapshot():
    service = Counter()
    with pytest.raises(ApprovalRequired) as exc:
        service.request("authorized_add", {"id": "A"}, idempotency_key="approve")
    ticket = exc.value.approval_id
    with pytest.raises(ApprovalRequired) as second:
        service.request("authorized_add", {"id": "A"}, idempotency_key="approve")
    assert second.value.approval_id == ticket
    assert not service.history and not service.records and not service.bus.events
    saved = json.loads(json.dumps(service.snapshot()))
    service.approve(ticket)
    service.restore(saved)
    assert service.approve(ticket).data["count"] == 1
    assert service.approve(ticket).duplicate
    assert service.request("authorized_add", {}, idempotency_key="approve").duplicate
    assert len(service.history) == 1
    with pytest.raises(ValueError):
        service.approve("missing")


@pytest.mark.parametrize("phase", ["before", "after"])
def test_approval_retry_after_timeout(phase):
    service = Counter(faults=FaultInjector(FaultPlan(timeout_rate=1, timeout_phase=phase)))
    with pytest.raises(ApprovalRequired) as exc:
        service.request("authorized_add", {"id": "A"})
    with pytest.raises(InjectedTimeout):
        service.approve(exc.value.approval_id)
    service.faults = FaultInjector()
    assert service.approve(exc.value.approval_id).duplicate == (phase == "after")
    assert len(service.history) == 1
    assert service.records["A"]["count"] == 1


def test_stale_approval_cannot_overwrite_newer_record():
    service = Counter()
    with pytest.raises(ApprovalRequired) as exc:
        service.request("authorized_add", {"id": "A"})
    service.request("add", {"id": "A"})
    before = service.snapshot()
    with pytest.raises(StaleVersion):
        service.approve(exc.value.approval_id)
    assert service.snapshot() == before


def test_preview_matches_commit_without_consuming_approval_or_fault():
    service = Counter(faults=FaultInjector(FaultPlan(delay_ms=(50, 50), duplicate_rate=1)))
    before = service.snapshot()
    preview = service.request("authorized_add", {"id": "A"}, dry_run=True)
    assert preview.dry_run and preview.version == 1
    assert service.snapshot() == before
    with pytest.raises(ApprovalRequired) as exc:
        service.request("authorized_add", {"id": "A"})
    assert service.approve(exc.value.approval_id).data == preview.data
    assert service.clock.now() == .05


@pytest.mark.parametrize("seed", range(12))
def test_random_request_sequences_never_mutate_on_dry_run(seed):
    rng = random.Random(seed)
    service = Counter(faults=FaultInjector(FaultPlan(
        seed=seed, timeout_rate=.3, duplicate_rate=.5, delay_ms=(1, 30),
        timeout_phase=rng.choice(["before", "after"]))))
    for _ in range(100):
        operation = rng.choice(["add", "authorized_add", "get", "invalid"])
        payload = {"id": rng.choice(["A", "B", "C"]), "amount": rng.randint(-1, 4)}
        kwargs = {"idempotency_key": rng.choice([None, "key1", "key2"]),
                  "expected_version": rng.choice([None, 0, 1, 10])}
        before = service.snapshot()
        try:
            service.request(operation, payload, dry_run=True, **kwargs)
        except (ValueError, StaleVersion):
            pass
        assert service.snapshot() == before
        # Interleave real mutations, errors, approvals, retries, and fault advances.
        try:
            service.request(operation, payload, **kwargs)
        except ApprovalRequired as exc:
            try:
                service.approve(exc.approval_id)
            except (InjectedTimeout, StaleVersion):
                pass
        except (InjectedTimeout, StaleVersion, ValueError):
            pass


def test_json_snapshot_replays_fault_sequence_and_is_detached():
    service = Counter(faults=FaultInjector(FaultPlan(seed=8, delay_ms=(1, 50), duplicate_rate=.5)))
    service.request("add", {"id": "A"}, idempotency_key="first")
    saved = json.loads(json.dumps(service.snapshot()))
    service.request("add", {"id": "A"})
    expected = service.snapshot()
    service.restore(saved)
    saved["records"]["A"]["count"] = 999
    service.request("add", {"id": "A"})
    assert service.snapshot() == expected
