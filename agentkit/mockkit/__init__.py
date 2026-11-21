"""Shared parts for mock services used by the synthetic worlds.

Interface only; implemented in the mock-services build. Every mock service keeps
versioned state, an append-only event history, optional human approvals,
idempotency keys, rejection of updates against a stale version, seeded fault
injection (timeouts, duplicate deliveries, delays), and an accelerated clock.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol


class MockError(Exception):
    pass


class StaleVersion(MockError):
    pass


class ApprovalRequired(MockError):
    def __init__(self, approval_id: str):
        super().__init__(approval_id)
        self.approval_id = approval_id


class InjectedTimeout(MockError):
    pass


class Clock(Protocol):
    def now(self) -> float: ...

    def advance(self, seconds: float) -> None: ...


@dataclass(frozen=True)
class FaultPlan:
    seed: int = 0
    timeout_rate: float = 0.0
    duplicate_rate: float = 0.0
    delay_ms: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class Response:
    ok: bool
    data: Mapping[str, Any] = field(default_factory=dict)
    version: int | None = None
    duplicate: bool = False
    dry_run: bool = False
