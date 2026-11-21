"""Thin client over SIE (Superlinked Inference Engine).

`from_env()` returns a real client when SIE_BASE_URL (self-hosted server) or
SIE_API_KEY (SIE Serverless) is set, otherwise the deterministic StubSIE.
Keys are read from the environment only and are never logged or traced.
"""
from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence

from .trace import Candidate


class SIE(Protocol):
    def encode(self, texts: Sequence[str], model: str) -> list[list[float]]: ...

    def score(self, query: str, documents: Sequence[str], model: str) -> list[float]: ...

    def extract(self, text: str, labels: Sequence[str], model: str) -> list[Mapping[str, Any]]: ...

    def classify(self, text: str, labels: Sequence[str], model: str) -> list[Candidate]: ...

    def generate(self, messages: Sequence[Mapping[str, str]], model: str, max_tokens: int = 256) -> str: ...


def from_env() -> SIE:
    raise NotImplementedError
