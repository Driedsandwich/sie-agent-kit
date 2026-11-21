"""A manually accelerated clock: no sleeping or wall-clock reads."""
import math


class SimClock:
    def __init__(self, start: float = 0.0):
        self._time = self._finite(start)

    @staticmethod
    def _finite(value):
        value = float(value)
        if not math.isfinite(value):
            raise ValueError("clock values must be finite")
        return value

    def now(self) -> float:
        return self._time

    def advance(self, seconds: float) -> None:
        seconds = self._finite(seconds)
        if seconds < 0:
            raise ValueError("clock cannot advance backwards")
        self._time = self._finite(self._time + seconds)

    def snapshot(self) -> float:
        return self._time

    def restore(self, snapshot: float) -> None:
        self._time = self._finite(snapshot)
