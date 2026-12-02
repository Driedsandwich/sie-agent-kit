"""Fuzzy name matching with a confidence and an explicit "no match" answer.

Scoring tiers (each returns 0..1; the final score is their weighted mean):
  lexical      token-level similarity, with words shared by many parties (e.g. "Synthetic", "Zed")
               weighted down by inverse document frequency over the party list. Deterministic, offline.
  sie_embed    cosine similarity of SIE `encode` vectors.
  sie_rerank   SIE `score` (cross-encoder) of the query against each party name, rescaled by a
               calibration range.
Only tiers with weight > 0 are called. With StubSIE the two SIE tiers are hash noise, so the default
offline profile gives them weight 0 (see domains/receivables.json). Thresholds come from
`t1.calibrate` or from configuration; they are not hard-coded claims about any model.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Mapping, Protocol, Sequence

from agentkit.sie import SIE

from .schema import MatchCandidate, MatchResult

# --- rough Devanagari -> Latin, enough to compare names with a Latin-script master list ---------
_VOWELS = {"अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ए": "e", "ऐ": "ai",
           "ओ": "o", "औ": "au", "ऑ": "o", "ऋ": "ri"}
_MATRAS = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o",
           "ौ": "au", "ॉ": "o", "ं": "n", "ँ": "n", "ः": "h", "ृ": "ri"}
_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
         "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d",
         "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y",
         "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h"}
_NUKTA = {"ज": "z", "ड": "r", "ढ": "rh", "फ": "f", "क": "q", "ख": "kh", "ग": "g"}
_PRECOMPOSED = {"ज़": "ज़", "ड़": "ड़", "ढ़": "ढ़", "फ़": "फ़", "क़": "क़",
                "ख़": "ख़", "ग़": "ग़"}
_STOP = frozenset("m s pvt ltd co and the upi cr neft imps rtgs mr mrs ji bhai sir".split())


def romanise(text: str) -> str:
    for src, dst in _PRECOMPOSED.items():
        text = text.replace(src, unicodedata.normalize("NFD", dst))
    text = unicodedata.normalize("NFC", text)
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in _VOWELS:
            out.append(_VOWELS[ch])
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])
        elif ch in _CONS:
            base = _CONS[ch]
            j = i + 1
            if j < n and text[j] == "़":
                base = _NUKTA.get(ch, base)
                j += 1
            nxt = text[j] if j < n else ""
            out.append(base)
            if nxt in _MATRAS or nxt == "्":
                i = j - 1 if nxt in _MATRAS else j
                if nxt == "्":
                    i = j
            else:
                word_end = not nxt or not ("ऀ" <= nxt <= "ॿ")
                if not word_end:
                    out.append("a")
                i = j - 1
        elif ch in ("्", "़"):
            pass
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def tokenize(text: str) -> list[str]:
    text = romanise(unicodedata.normalize("NFKC", text)).lower()
    return [t for t in re.findall(r"[a-z0-9]+", text) if t not in _STOP]


def token_similarity(query: str, name: str) -> float:
    ratio = SequenceMatcher(None, query, name).ratio()
    if len(query) >= 3 and name.startswith(query):
        ratio = max(ratio, 0.85)
    return ratio


@dataclass(frozen=True)
class Party:
    id: str
    name: str
    aliases: tuple[str, ...] = ()


class PartyIndex:
    def __init__(self, parties: Sequence[Party]):
        if not parties:
            raise ValueError("PartyIndex needs at least one party")
        self.parties = tuple(parties)
        n = len(self.parties)
        df: dict[str, int] = {}
        for p in self.parties:
            for tok in set(tokenize(p.name)):
                df[tok] = df.get(tok, 0) + 1
        self.weight = {tok: max(0.0, math.log(n / count)) if n > 1 else 1.0 for tok, count in df.items()}

    def variants(self, party: Party) -> list[list[str]]:
        return [tokenize(v) for v in (party.name, *party.aliases) if tokenize(v)]

    def token_weight(self, tok: str) -> float:
        # Alias-only tokens are treated as moderately distinctive.
        return self.weight.get(tok, 1.0)


class NameScorer(Protocol):
    name: str

    def score(self, query: str, index: PartyIndex) -> dict[str, float]: ...


class LexicalScorer:
    name = "lexical"

    def score(self, query: str, index: PartyIndex) -> dict[str, float]:
        q_tokens = tokenize(query)
        result: dict[str, float] = {}
        for party in index.parties:
            best = 0.0
            for tokens in index.variants(party):
                total = sum(index.token_weight(t) for t in tokens)
                if total <= 0 or not q_tokens:
                    continue
                # share of the party's (idf-weighted) name that the query explains ...
                party_cov = sum(index.token_weight(t) * max(token_similarity(q, t) for q in q_tokens)
                                for t in tokens) / total
                # ... discounted when the query carries words the party name does not explain
                query_cov = sum(max(token_similarity(q, t) for t in tokens) for q in q_tokens) / len(q_tokens)
                best = max(best, party_cov * (0.5 + 0.5 * query_cov))
            result[party.id] = round(best, 4)
        return result


class SieEmbedScorer:
    name = "sie_embed"

    def __init__(self, sie: SIE, model: str):
        self.sie, self.model = sie, model

    def score(self, query: str, index: PartyIndex) -> dict[str, float]:
        vectors = self.sie.encode([query] + [p.name for p in index.parties], self.model)
        q, rest = vectors[0], vectors[1:]
        def cos(a, b):
            na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
            return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0
        return {p.id: round(max(0.0, cos(q, v)), 4) for p, v in zip(index.parties, rest)}


class SieRerankScorer:
    name = "sie_rerank"

    def __init__(self, sie: SIE, model: str, lo: float = 0.0, hi: float = 1.0):
        if hi <= lo:
            raise ValueError("calibration range needs hi > lo")
        self.sie, self.model, self.lo, self.hi = sie, model, lo, hi
        self.raw_min: float | None = None       # smallest and largest raw score seen, to check lo / hi against
        self.raw_max: float | None = None

    def score(self, query: str, index: PartyIndex) -> dict[str, float]:
        raw = self.sie.score(query, [p.name for p in index.parties], self.model)
        if raw:
            self.raw_min = min(raw) if self.raw_min is None else min(self.raw_min, min(raw))
            self.raw_max = max(raw) if self.raw_max is None else max(self.raw_max, max(raw))
        return {p.id: round(min(1.0, max(0.0, (s - self.lo) / (self.hi - self.lo))), 4)
                for p, s in zip(index.parties, raw)}


@dataclass(frozen=True)
class MatchConfig:
    accept: float = 0.62          # top score needed to accept
    floor: float = 0.35           # below this the answer is "no match"
    min_margin: float = 0.10      # top - runner-up needed to accept
    top_k: int = 3


@dataclass
class Matcher:
    index: PartyIndex
    scorers: Sequence[tuple[NameScorer, float]]
    config: MatchConfig = field(default_factory=MatchConfig)

    def ran(self) -> list[str]:
        return [s.name for s, w in self.scorers if w > 0]

    def scores(self, query: str) -> dict[str, dict[str, float]]:
        active = [(s, w) for s, w in self.scorers if w > 0]
        if not active:
            raise ValueError("no scorer has positive weight")
        per = {s.name: s.score(query, self.index) for s, _ in active}
        total_w = sum(w for _, w in active)
        out = {}
        for party in self.index.parties:
            parts = {name: per[name][party.id] for name in per}
            out[party.id] = {"combined": round(sum(w * parts[s.name] for s, w in active) / total_w, 4), **parts}
        return out

    def match(self, query: str | None) -> MatchResult:
        c = self.config
        if not query or not tokenize(query):
            return MatchResult(query, "no_match", 0.0, None, 0.0, "no payer name was found in the input")
        scored = self.scores(query)
        names = {p.id: p.name for p in self.index.parties}
        ranked = sorted(scored.items(), key=lambda kv: (-kv[1]["combined"], kv[0]))
        cands = tuple(MatchCandidate(pid, names[pid], parts["combined"],
                                     {k: v for k, v in parts.items() if k != "combined"})
                      for pid, parts in ranked[:c.top_k])
        top = cands[0].score
        second = cands[1].score if len(cands) > 1 else 0.0
        margin = round(top - second, 4)
        if top < c.floor:
            return MatchResult(query, "no_match", top, None, margin,
                               f"best candidate {cands[0].name!r} scored {top:.2f} < floor {c.floor:.2f}: no match",
                               cands)
        if top >= c.accept and margin >= c.min_margin:
            return MatchResult(query, "matched", top, cands[0].party_id, margin,
                               f"{cands[0].name!r} scored {top:.2f} >= {c.accept:.2f} with margin {margin:.2f}",
                               cands)
        why = (f"top two candidates are too close (margin {margin:.2f} < {c.min_margin:.2f})"
               if top >= c.accept else f"best score {top:.2f} is between floor {c.floor:.2f} and accept {c.accept:.2f}")
        return MatchResult(query, "ambiguous", top, None, margin, why + ": not guessing", cands)
