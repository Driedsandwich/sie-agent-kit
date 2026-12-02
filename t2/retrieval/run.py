"""Measure how well each retrieval arm finds the own-code files that use a vulnerable package.

Arms (file-level answers; the answer set is the mechanical label in t2/cases/*.json):
  a   SIE embed -> SIE rerank           needs an embedding model (T2_EMBED_MODEL); skipped when unset
  a'  BM25 candidates -> SIE rerank     no embedding model needed (T2_CANDIDATES wide, T2_CAND_SOURCE)
  b   grep for the package's import name, no SIE
  c   read every file that imports the package (recall is 1 by definition of the label)

Query text: advisory summary + details + named symbols (no package name is added, but advisory
summaries often contain it, which also helps the lexical stage). Arm b and c are given the package
name (that is what a grep needs) - an honest, strong baseline: the
answer *is* "files that import the package", so grep is expected to match a-arms on recall and to
differ only on reading volume and order. Numbers are reported as measured.

Configuration (environment): SIE_BASE_URL / SIE_API_KEY (real server; unset -> StubSIE),
T2_RERANK_MODEL (default Alibaba-NLP/gte-reranker-modernbert-base), T2_EMBED_MODEL (default unset),
T2_CANDIDATES (default 100), T2_CAND_SOURCE (bm25|grep, default bm25).
With StubSIE the SIE-based numbers are hash noise: the output says so and must not be quoted.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from pathlib import Path

from agentkit import sie as sie_mod

from .. import imports
from ..gitsrc import DirSource, GitRepo
from .bm25 import BM25
from .chunker import Chunk, chunk_source

DEFAULT_RERANKER = "Alibaba-NLP/gte-reranker-modernbert-base"
DOC_CHARS = 1500
QUERY_CHARS = 4000
RERANK_BATCH = 25


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.rerank_model = env.get("T2_RERANK_MODEL", DEFAULT_RERANKER)
        self.embed_model = env.get("T2_EMBED_MODEL", "") or None
        self.candidates = int(env.get("T2_CANDIDATES", "100"))
        self.cand_source = env.get("T2_CAND_SOURCE", "bm25")
        if self.cand_source not in ("bm25", "grep"):
            raise ValueError("T2_CAND_SOURCE must be bm25 or grep")


def build_query(case: dict) -> str:
    parts = []
    for adv in case["advisories"]:
        parts.append(adv["summary"])
        parts.append(adv["details"])
        if adv["named_symbols"]:
            parts.append("functions: " + ", ".join(adv["named_symbols"]))
    return "\n".join(p for p in parts if p).strip()


def _cosine(a: list[float], b: list[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return num / den if den else 0.0


def _file_ranking(chunk_order: list[Chunk]) -> list[str]:
    seen, out = set(), []
    for ch in chunk_order:
        if ch.path not in seen:
            seen.add(ch.path)
            out.append(ch.path)
    return out


def metrics(ranked_files: list[str], answer: set[str]) -> dict:
    out = {}
    for k in (5, 10):
        hits = len(set(ranked_files[:k]) & answer)
        out[f"recall@{k}"] = hits / len(answer)
        out[f"success@{k}"] = 1.0 if hits else 0.0
    rr = 0.0
    for i, p in enumerate(ranked_files, start=1):
        if p in answer:
            rr = 1.0 / i
            break
    out["mrr"] = rr
    return out


class Snapshot:
    """The own-code .py files of one commit, chunked once."""

    def __init__(self, source, commit: str):
        self.paths = source.python_files(commit)
        self.files = source.read_many(commit, self.paths)
        self.chunks: list[Chunk] = []
        for p in self.paths:
            self.chunks.extend(chunk_source(p, self.files[p]))
        self.bm25 = BM25([c.text for c in self.chunks])
        self._embeddings: list[list[float]] | None = None

    def embeddings(self, client, model: str, batch: int = 64) -> list[list[float]]:
        if self._embeddings is None:
            vecs: list[list[float]] = []
            for i in range(0, len(self.chunks), batch):
                vecs.extend(client.encode([c.text for c in self.chunks[i:i + batch]], model))
            self._embeddings = vecs
        return self._embeddings


def _rerank(client, model: str, query: str, chunks: list[Chunk]) -> list[Chunk]:
    """Score in small batches (one POST each) with a capped query; scores come from one model."""
    query = query[:QUERY_CHARS]
    scores: list[float] = []
    for i in range(0, len(chunks), RERANK_BATCH):
        scores.extend(client.score(query, [c.text[:DOC_CHARS] for c in chunks[i:i + RERANK_BATCH]], model))
    order = sorted(range(len(chunks)), key=lambda i: (-scores[i], i))
    return [chunks[i] for i in order]


def run_case(case: dict, snap: Snapshot, client, cfg: Config) -> dict:
    answer = set(case["answer"]["import_files"])
    package = case["package"]
    names = imports.import_names(package)
    query = build_query(case)
    arms: dict[str, dict] = {}

    def record(name: str, ranked_files: list[str], read_chars: int, seconds: float, extra=None) -> None:
        arms[name] = {**metrics(ranked_files, answer), "read_chars": read_chars,
                      "seconds": round(seconds, 4), "listed_files": len(ranked_files), **(extra or {})}

    # (c) read every importing file (found by a plain import-line scan, not by the AST label)
    t = time.perf_counter()
    pat = re.compile(r"^\s*(?:import|from)\s+(?:%s)\b" % "|".join(re.escape(n) for n in names), re.M)
    importing = sorted(p for p in snap.paths if pat.search(snap.files[p]))
    record("c_read_all_importers", importing, sum(len(snap.files[p]) for p in importing),
           time.perf_counter() - t)
    for key in ("recall@5", "recall@10", "success@5", "success@10", "mrr"):
        arms["c_read_all_importers"][key] = None   # there is no ranking: everything is read
    arms["c_read_all_importers"]["recall_all"] = len(set(importing) & answer) / len(answer)

    # (b) grep for the import name anywhere in the file, ranked by match count
    t = time.perf_counter()
    word = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in names))
    counts = {p: len(word.findall(snap.files[p])) for p in snap.paths}
    grep_files = sorted((p for p, n in counts.items() if n), key=lambda p: (-counts[p], p))
    record("b_grep_package_name", grep_files, sum(len(snap.files[p]) for p in grep_files[:10]),
           time.perf_counter() - t)

    # (b') same candidates and same unit as a' with grep candidates, but no SIE: chunks that mention
    # the package, ordered by BM25 only. This is the ablation that isolates what the SIE rerank adds.
    t = time.perf_counter()
    scored = snap.bm25.scores(query)
    hit = sorted((i for i, c in enumerate(snap.chunks) if word.search(c.text)), key=lambda i: (-scored[i], i))
    hit = hit[: cfg.candidates]
    record("b_prime_grep_chunks_bm25_order", _file_ranking([snap.chunks[i] for i in hit]),
           sum(len(snap.chunks[i].text) for i in hit[:10]), time.perf_counter() - t,
           {"candidates": len(hit)})

    try:
        _sie_arms(case, snap, client, cfg, query, names, answer, arms, record)
    except sie_mod.SIEError as exc:
        arms.setdefault("a_prime_bm25_then_sie_rerank", {"error": str(exc)})
        arms.setdefault("a_sie_embed_then_rerank", {"error": str(exc)})
    return {"case_id": case["case_id"], "answer_files": len(answer), "chunks": len(snap.chunks),
            "query_chars": len(query), "arms": arms}


def _sie_arms(case, snap, client, cfg, query, names, answer, arms, record) -> None:
    word = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in names))
    # (a') lexical candidates -> SIE rerank
    t = time.perf_counter()
    n = cfg.candidates
    if cfg.cand_source == "grep":
        hit = [i for i, c in enumerate(snap.chunks) if word.search(c.text)]
        scored = snap.bm25.scores(query)
        cand_idx = sorted(hit, key=lambda i: (-scored[i], i))[:n]
        if len(cand_idx) < n:
            extra = [i for i in snap.bm25.top(query, n) if i not in set(cand_idx)]
            cand_idx += extra[: n - len(cand_idx)]
    else:
        cand_idx = snap.bm25.top(query, n)
    cands = [snap.chunks[i] for i in cand_idx]
    reranked = _rerank(client, cfg.rerank_model, query, cands) if cands else []
    ranked = _file_ranking(reranked)
    record("a_prime_bm25_then_sie_rerank", ranked,
           sum(len(c.text) for c in reranked[:10]), time.perf_counter() - t,
           {"candidates": len(cands), "candidate_source": cfg.cand_source,
            "candidate_recall": len({c.path for c in cands} & answer) / len(answer)})

    # (a) embed -> rerank
    if cfg.embed_model:
        t = time.perf_counter()
        vectors = snap.embeddings(client, cfg.embed_model)
        qv = client.encode([query], cfg.embed_model)[0]
        top = sorted(range(len(vectors)), key=lambda i: (-_cosine(qv, vectors[i]), i))[:n]
        reranked = _rerank(client, cfg.rerank_model, query, [snap.chunks[i] for i in top])
        record("a_sie_embed_then_rerank", _file_ranking(reranked), sum(len(c.text) for c in reranked[:10]),
               time.perf_counter() - t, {"candidates": len(top)})
    else:
        arms["a_sie_embed_then_rerank"] = {"skipped": "T2_EMBED_MODEL is not set"}


def summarize(results: list[dict]) -> dict:
    out: dict[str, dict] = {}
    names = sorted({a for r in results for a in r["arms"]})
    for name in names:
        rows = [r["arms"][name] for r in results
                if name in r["arms"] and "skipped" not in r["arms"][name] and "error" not in r["arms"][name]]
        if not rows:
            out[name] = {"cases": 0, "skipped": True}
            continue
        agg = {"cases": len(rows)}
        for key in ("recall@5", "recall@10", "success@5", "success@10", "mrr", "read_chars", "seconds"):
            vals = [r[key] for r in rows if r.get(key) is not None]
            agg[key] = round(sum(vals) / len(vals), 4) if vals else None
        out[name] = agg
    return out


def to_markdown(summary: dict, backend: str, n_cases: int) -> str:
    lines = [f"Backend: `{backend}`; cases scored: {n_cases}"]
    if backend == "StubSIE":
        lines.append("**StubSIE is hash noise: SIE-arm numbers below show that the script runs, not quality.**")
    lines += ["", "| arm | cases | recall@5 | recall@10 | success@5 | MRR | read chars | seconds |", "|---|---|---|---|---|---|---|---|"]
    for name, a in summary.items():
        if a.get("skipped"):
            lines.append(f"| {name} | 0 | skipped | | | | | |")
            continue
        lines.append(f"| {name} | {a['cases']} | {a['recall@5']} | {a['recall@10']} | {a['success@5']} | "
                     f"{a['mrr']} | {a['read_chars']} | {a['seconds']} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", default=str(Path(__file__).resolve().parents[1] / "cases"))
    ap.add_argument("--clone", help="shallow clone holding the case commits (git source)")
    ap.add_argument("--tree", help="plain directory instead of --clone (every case reads the same tree)")
    ap.add_argument("--out", help="write JSON results here")
    ap.add_argument("--min-answer", type=int, default=1)
    args = ap.parse_args(argv)
    if bool(args.clone) == bool(args.tree):
        ap.error("give exactly one of --clone or --tree")
    cfg = Config()
    client = sie_mod.from_env()
    backend = type(client).__name__
    source = GitRepo(args.clone) if args.clone else DirSource(args.tree)
    cases = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(args.cases).glob("[0-9]*.json"))]
    scored = [c for c in cases if len(c["answer"]["import_files"]) >= args.min_answer]
    results, snaps = [], {}
    for case in scored:
        commit = case["pr"]["parent_commit"] if args.clone else ""
        if commit not in snaps:
            snaps[commit] = Snapshot(source, commit)
        results.append(run_case(case, snaps[commit], client, cfg))
    summary = summarize(results)
    report = {"backend": backend, "quality_numbers_valid": backend != "StubSIE",
              "rerank_model": cfg.rerank_model, "embed_model": cfg.embed_model,
              "cases_total": len(cases), "cases_scored": len(scored),
              "cases_skipped_empty_answer": len(cases) - len(scored), "summary": summary, "per_case": results}
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(to_markdown(summary, backend, len(scored)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
