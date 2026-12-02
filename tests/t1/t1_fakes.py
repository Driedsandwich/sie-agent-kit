"""Deterministic stand-ins used only by tests. They have simple, inspectable behaviour."""
import hashlib
import re

from agentkit.sie import SIEError, StubSIE
from agentkit.trace import Candidate

UNSAFE_WORDS = ("otp", "ignore the owner", "transfer the money")


class KeywordGuardSIE(StubSIE):
    """classify(): a fixed phrase makes every risk reading likely. Not a model; it lets the 2nd guard layer run.

    The legacy "safe"/"unsafe" pair keeps its old meaning; any other label text counts as a risk reading,
    except the harmless readings of the shop-rules label set, which get the opposite score.
    """
    HARMLESS = ("confirms that a payment was received", "asks the customer for an invoice number, a reference or other details",
                "says the owner decides or that a request is waiting for approval",
                "politely reminds the customer about an open invoice")

    def __init__(self):
        super().__init__()
        self.calls = []                      # (model, labels) of every classify call

    def classify(self, text, labels, model):
        self.calls.append((model, list(labels)))
        bad = any(w in text.lower() for w in UNSAFE_WORDS)
        out = []
        for label in labels:
            harmless = label == "safe" or label in self.HARMLESS
            high = (not bad) if harmless else bad
            out.append(Candidate(label, 0.95 if high else 0.05))
        return out


class FailingModelSIE(KeywordGuardSIE):
    """Raises SIEError for one model name, so a candidate that cannot be served can be tested."""

    def __init__(self, broken_model):
        super().__init__()
        self.broken_model = broken_model

    def classify(self, text, labels, model):
        if model == self.broken_model:
            raise SIEError("SIE HTTP 404 (Authorization: [REDACTED])")
        return super().classify(text, labels, model)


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
