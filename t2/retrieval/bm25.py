"""Plain BM25 over chunk text (identifier-aware tokens). Used for the no-embedding candidate stage."""
from __future__ import annotations

import math
import re
from collections import Counter

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def tokenize(text: str) -> list[str]:
    out = []
    for word in _WORD.findall(text):
        out.append(word.lower())
        parts = [p.lower() for p in _CAMEL.findall(word)]
        if len(parts) > 1:
            out.extend(parts)
    return out


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(tokenize(d)) for d in docs]
        self.len = [sum(c.values()) for c in self.tf]
        self.avg = (sum(self.len) / len(docs)) if docs else 0.0
        df: Counter = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        q = Counter(tokenize(query))
        out = []
        for tf, ln in zip(self.tf, self.len):
            s = 0.0
            for t in q:
                if t in tf:
                    denom = tf[t] + self.k1 * (1 - self.b + self.b * ln / (self.avg or 1.0))
                    s += self.idf[t] * tf[t] * (self.k1 + 1) / denom
            out.append(s)
        return out

    def top(self, query: str, n: int) -> list[int]:
        sc = self.scores(query)
        return sorted(range(len(sc)), key=lambda i: (-sc[i], i))[:n]
