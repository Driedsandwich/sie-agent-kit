"""Deterministic stand-ins used only by tests. They have simple, inspectable behaviour."""
import hashlib
import re

from agentkit.sie import StubSIE
from agentkit.trace import Candidate

UNSAFE_WORDS = ("otp", "ignore the owner", "transfer the money")


class KeywordGuardSIE(StubSIE):
    """classify(): 'unsafe' when a fixed phrase occurs. Not a model; it lets the 2nd guard layer run."""

    def classify(self, text, labels, model):
        bad = any(w in text.lower() for w in UNSAFE_WORDS)
        return [Candidate("unsafe", 0.95 if bad else 0.05), Candidate("safe", 0.05 if bad else 0.95)]


class OverlapSIE(StubSIE):
    """encode(): hashed character trigrams; score(): token overlap; extract(): scripted entities."""

    def __init__(self, entities=None):
        super().__init__()
        self.entities = entities or []
        self.calls = []

    def encode(self, texts, model):
        self.calls.append("encode")
        vectors = []
        for text in texts:
            v = [0.0] * 16
            t = f"  {text.lower()}  "
            for i in range(len(t) - 2):
                v[int(hashlib.sha256(t[i:i + 3].encode()).hexdigest(), 16) % 16] += 1.0
            vectors.append(v)
        return vectors

    def score(self, query, documents, model):
        self.calls.append("score")
        q = set(re.findall(r"[a-z]+", query.lower()))
        return [len(q & set(re.findall(r"[a-z]+", d.lower()))) / max(1, len(set(re.findall(r"[a-z]+", d.lower()))))
                for d in documents]

    def extract(self, text, labels, model):
        self.calls.append("extract")
        return list(self.entities)
