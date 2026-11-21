"""Public records and errors, compatible with the original interfaces."""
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
    """A transport timeout; the caller cannot infer commit status."""


class Clock(Protocol):
    def now(self) -> float: ...
    def advance(self, seconds: float) -> None: ...


@dataclass(frozen=True)
class FaultPlan:
    seed: int = 0
    timeout_rate: float = 0.0
    duplicate_rate: float = 0.0
    delay_ms: tuple[int, int] = (0, 0)
    timeout_phase: str = "before"

    def __post_init__(self):
        if not 0 <= self.timeout_rate <= 1 or not 0 <= self.duplicate_rate <= 1:
            raise ValueError("fault rates must be between zero and one")
        if self.timeout_phase not in {"before", "after"}:
            raise ValueError("timeout_phase must be 'before' or 'after'")
        if (len(self.delay_ms) != 2
                or any(type(n) is not int for n in self.delay_ms)
                or not 0 <= self.delay_ms[0] <= self.delay_ms[1]):
            raise ValueError("delay_ms must be an ordered pair of nonnegative integers")


@dataclass(frozen=True)
class Response:
    ok: bool
    data: Mapping[str, Any] = field(default_factory=dict)
    version: int | None = None
    duplicate: bool = False
    dry_run: bool = False
