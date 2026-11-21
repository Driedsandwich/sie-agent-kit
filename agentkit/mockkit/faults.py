"""Fault decisions depend only on a plan's seed and zero-based call index."""
from dataclasses import asdict, dataclass
import random
from .models import FaultPlan, InjectedTimeout


@dataclass(frozen=True)
class FaultDecision:
    timeout: bool
    duplicate: bool
    delay_seconds: float
    timeout_phase: str

    def before(self, clock):
        clock.advance(self.delay_seconds)
        if self.timeout and self.timeout_phase == "before":
            raise InjectedTimeout("request timed out")

    def after(self):
        if self.timeout and self.timeout_phase == "after":
            raise InjectedTimeout("request timed out")


class FaultInjector:
    def __init__(self, plan: FaultPlan | None = None):
        self.plan = plan or FaultPlan()
        self.call_index = 0

    def decision(self, call_index: int) -> FaultDecision:
        if call_index < 0:
            raise ValueError("call index must be nonnegative")
        rng = random.Random(f"{self.plan.seed}:{call_index}")
        return FaultDecision(
            rng.random() < self.plan.timeout_rate,
            rng.random() < self.plan.duplicate_rate,
            rng.randint(*self.plan.delay_ms) / 1000,
            self.plan.timeout_phase,
        )

    def next(self) -> FaultDecision:
        decision = self.decision(self.call_index)
        self.call_index += 1
        return decision

    def snapshot(self) -> dict:
        return {"plan": asdict(self.plan), "call_index": self.call_index}

    def restore(self, snapshot: dict) -> None:
        plan = dict(snapshot["plan"])
        plan["delay_ms"] = tuple(plan["delay_ms"])
        self.plan = FaultPlan(**plan)
        self.call_index = snapshot["call_index"]
