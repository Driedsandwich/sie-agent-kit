"""Evidence for a dependency decision: which own-code chunks use the package, ranked by SIE or by BM25.

`gather` is what `Remediator.analyze_dependency` calls. It never changes a decision: the evidence is
material a person reads when approving, and the decision (upgrade / defer / stop) is made before it.

Candidates: chunks (`retrieval.chunker.chunk_source`) whose text names the package (its import name or
distribution name), in BM25 order against the advisory query, at most `candidates` of them (same as the
b' arm of `retrieval/run.py`). With a SIE client those candidates are reranked in small POSTs (same
batch size, document cap and query cap as `retrieval.run._rerank`); without one, or when SIE fails, the
BM25 order is used and `evidence_backend` says "bm25".

Definitions (also in t2/README.md):
  read_chars  characters of the full text of the returned chunks (what a reader would have to read)
  sent_chars  characters sent to SIE (query + capped documents, summed over all POSTs)
  seconds     wall time of the whole evidence step; sie_seconds only the time spent inside SIE calls
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass

from agentkit import sie as sie_mod

from . import imports, osv
from .retrieval.bm25 import BM25
from .retrieval.chunker import Chunk, chunk_source
from .retrieval.run import DEFAULT_RERANKER, DOC_CHARS, QUERY_CHARS, RERANK_BATCH, build_query

EXCERPT_CHARS = 200
DEFAULT_K = 5
DEFAULT_CANDIDATES = 100
DECISION_NOTE = ("evidence is material for the person who approves; it never changes the decision "
                 "(upgrade / defer / stop), which is made before it")


class ChunkIndex:
    """All own-code chunks of one tree plus a BM25 index over them (built once per tree)."""

    def __init__(self, files: dict[str, str]):
        self.chunks: list[Chunk] = []
        for path in sorted(files):
            self.chunks.extend(chunk_source(path, files[path]))
        self.bm25 = BM25([c.text for c in self.chunks])


def files_key(files: dict[str, str]) -> tuple:
    return tuple((p, len(files[p])) for p in sorted(files))


def package_pattern(package: str) -> re.Pattern:
    names = set(imports.import_names(package)) | {osv.normalize_name(package)}
    return re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n))))


def build_evidence_query(package: str, vulns: list[dict]) -> str:
    """Package name + advisory summaries / details / named functions (same text as retrieval.run.build_query)."""
    return (f"{osv.normalize_name(package)}\n" + build_query({"advisories": vulns})).strip()


def _item(chunk: Chunk, score: float) -> dict:
    return {"path": chunk.path, "symbol": chunk.qualname, "lines": [chunk.start, chunk.end],
            "score": round(float(score), 6), "excerpt": chunk.text[:EXCERPT_CHARS]}


def _reason(exc: Exception) -> str:
    # SIEError text is already sanitized (no body, no credentials). Anything else: the class name only,
    # so no URL or path can end up in an output.
    return str(exc)[:200] if isinstance(exc, sie_mod.SIEError) else type(exc).__name__


def rerank_scores(client, model: str, query: str, chunks: list[Chunk], stats: dict) -> list[float]:
    """Scores in small POSTs (like retrieval.run._rerank) while counting calls, seconds and characters."""
    query = query[:QUERY_CHARS]
    scores: list[float] = []
    for i in range(0, len(chunks), RERANK_BATCH):
        docs = [c.text[:DOC_CHARS] for c in chunks[i:i + RERANK_BATCH]]
        stats["calls"] += 1
        stats["sent_chars"] += len(query) + sum(len(d) for d in docs)
        started = time.perf_counter()
        try:
            part = client.score(query, docs, model)
        finally:
            stats["seconds"] += time.perf_counter() - started
        values = [float(x) for x in part]
        if len(values) != len(docs) or not all(math.isfinite(v) for v in values):
            raise ValueError("SIE score reply does not match the documents sent")
        scores.extend(values)
    return scores


@dataclass
class Evidence:
    items: list[dict]
    info: dict


def is_test_path(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    return any(p in ("tests", "test", "testing") for p in parts[:-1]) or parts[-1].startswith("test_") \
        or parts[-1].endswith("_test.py") or parts[-1] == "conftest.py"


def gather(index: ChunkIndex, package: str, vulns: list[dict], *, client=None, model: str | None = None,
           k: int = DEFAULT_K, candidates: int = DEFAULT_CANDIDATES) -> Evidence:
    started = time.perf_counter()
    query = build_evidence_query(package, vulns)
    pattern = package_pattern(package)
    scored = index.bm25.scores(query)
    # evidence is the project's own code that uses the package; test files are left out (they are where tests are
    # chosen from, not what a reviewer reads to judge reach)
    hit = sorted((i for i, c in enumerate(index.chunks) if pattern.search(c.text) and not is_test_path(c.path)),
                 key=lambda i: (-scored[i], i))
    cand = hit[:candidates]
    stats = {"calls": 0, "seconds": 0.0, "sent_chars": 0}
    info: dict = {"backend": "bm25", "model": None, "client": None, "sie_calls": 0, "sie_seconds": 0.0,
                  "seconds": 0.0, "read_chars": 0, "sent_chars": 0, "candidates": len(cand),
                  "candidates_matching": len(hit), "chunks_total": len(index.chunks), "k": k,
                  "query_chars": len(query), "fallback_reason": None, "note": None,
                  "decision_unchanged": DECISION_NOTE}
    chosen: list[tuple[Chunk, float]] = [(index.chunks[i], scored[i]) for i in cand[:k]]
    if client is not None:
        info["client"] = type(client).__name__
        info["model"] = model or DEFAULT_RERANKER
        if info["client"] == "StubSIE":
            info["note"] = "StubSIE scores are hash noise; this order is not a quality result"
    if not cand:
        info["note"] = ((info["note"] + "; ") if info["note"] else "") + \
            "no chunk names the package, so nothing was ranked and SIE was not called"
    elif client is not None:
        try:
            scores = rerank_scores(client, info["model"], query, [index.chunks[i] for i in cand], stats)
            order = sorted(range(len(cand)), key=lambda j: (-scores[j], j))
            chosen = [(index.chunks[cand[j]], scores[j]) for j in order[:k]]
            info["backend"] = "sie_rerank"
        except Exception as exc:   # SIEError, a bad reply, a network error: fall back to the BM25 order
            info["fallback_reason"] = _reason(exc)
    info.update(sie_calls=stats["calls"], sie_seconds=round(stats["seconds"], 4), sent_chars=stats["sent_chars"],
                read_chars=sum(len(c.text) for c, _ in chosen), seconds=round(time.perf_counter() - started, 4))
    return Evidence([_item(c, s) for c, s in chosen], info)


def evidence_files(items: list[dict]) -> list[str]:
    """File paths of the evidence in rank order, each once."""
    seen, out = set(), []
    for it in items:
        if it["path"] not in seen:
            seen.add(it["path"])
            out.append(it["path"])
    return out
