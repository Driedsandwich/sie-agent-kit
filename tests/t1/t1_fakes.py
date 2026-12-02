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


class RealLookingSIE:
    """Not a StubSIE, so the pipeline treats it as a real server (SIE layers on). Offline stand-in for the machine
    that has no embedding model: `encode` raises, so a run that reaches it proves the embedding scorer was not
    selected. `score` is token overlap scaled by `scale`; `classify` behaves like KeywordGuardSIE. Calls are
    recorded as (operation, model)."""
    HARMLESS = KeywordGuardSIE.HARMLESS

    def __init__(self, entities=None, scale=1.0, offset=0.0, rerank="overlap"):
        """rerank="lexical": `score` returns the same numbers as the lexical name scorer, so a blend with it leaves
        the match results unchanged (an end-to-end run then isolates the other layers)."""
        self.entities, self.scale, self.offset, self.rerank = entities or [], scale, offset, rerank
        self.calls = []

    def encode(self, texts, model):
        self.calls.append(("encode", model))
        raise AssertionError("encode must not be called: no embedding model is available on this server")

    def score(self, query, documents, model):
        self.calls.append(("score", model))
        if self.rerank == "lexical":
            from t1.match import LexicalScorer, Party, PartyIndex
            index = PartyIndex([Party(str(i), d) for i, d in enumerate(documents)])
            scores = LexicalScorer().score(query, index)
            return [scores[str(i)] for i in range(len(documents))]
        q = set(re.findall(r"[a-z]+", query.lower()))
        return [self.offset + self.scale * len(q & set(re.findall(r"[a-z]+", d.lower()))) /
                max(1, len(set(re.findall(r"[a-z]+", d.lower())))) for d in documents]

    def extract(self, text, labels, model):
        self.calls.append(("extract", model))
        return list(self.entities)

    def classify(self, text, labels, model):
        self.calls.append(("classify", model))
        bad = any(w in text.lower() for w in UNSAFE_WORDS)
        out = []
        for label in labels:
            harmless = label == "safe" or label in self.HARMLESS
            out.append(Candidate(label, 0.95 if ((not bad) if harmless else bad) else (0.05 if harmless else 0.0)))
        return out

    def generate(self, messages, model, max_tokens=256):
        raise AssertionError("generate is not used by t1")
