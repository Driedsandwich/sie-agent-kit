"""Scripts that pick thresholds on the first half of a fixed labelled set and measure on the second.

    python -m t1.calibrate match [--fixtures DIR] [--out FILE]
    python -m t1.calibrate guard [--fixtures DIR] [--out FILE]

Fixtures live in tests/t1/fixtures (synthetic, label_source = author). The split is by file order:
rows [0, n/2) choose the threshold, rows [n/2, n) are only measured. Every report names its backend;
numbers produced with the offline StubSIE describe plumbing, not model quality.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

from agentkit.sie import SIE, StubSIE
from agentkit.sie import from_env as sie_from_env

from .domains import receivables
from .guard import Guard, count_errors, fixed_checks
from .match import LexicalScorer, MatchConfig, Matcher, NameScorer, Party, PartyIndex

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "t1" / "fixtures"


def load_jsonl(path: Path) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if any(r.get("label_source") != "author" for r in rows):
        raise ValueError(f"{path.name}: every row must carry label_source == 'author'")
    return rows


def split_halves(rows: Sequence[Any]) -> tuple[list, list]:
    mid = len(rows) // 2
    return list(rows[:mid]), list(rows[mid:])


def backend_name(sie: SIE | None) -> str:
    return "stub" if sie is None or isinstance(sie, StubSIE) else "sie"


# --- matching ---------------------------------------------------------------------------------
def _outcomes(matcher: Matcher, rows: Sequence[dict]) -> list[dict]:
    out = []
    for r in rows:
        res = matcher.match(r["query"])
        out.append({"id": r["id"], "truth": r["party_id"], "status": res.status, "party": res.party_id,
                    "top": res.candidates[0].score if res.candidates else 0.0, "margin": res.margin})
    return out


def _score_matching(outcomes: Sequence[dict]) -> dict:
    accepted_correct = sum(o["status"] == "matched" and o["party"] == o["truth"] for o in outcomes)
    false_accept = sum(o["status"] == "matched" and o["party"] != o["truth"] for o in outcomes)
    asked_back = sum(o["status"] != "matched" and o["truth"] is not None for o in outcomes)
    correct_no_match = sum(o["status"] != "matched" and o["truth"] is None for o in outcomes)
    return {"n": len(outcomes), "accepted_correct": accepted_correct, "false_accept": false_accept,
            "asked_back_but_matchable": asked_back, "correctly_not_matched": correct_no_match}


def calibrate_match(parties: Sequence[Party], rows: Sequence[dict], scorers: Sequence[tuple[NameScorer, float]],
                    base: MatchConfig | None = None, sie: SIE | None = None) -> dict:
    base = base or MatchConfig()
    dev, test = split_halves(rows)
    index = PartyIndex(parties)
    probe = Matcher(index, scorers, base)
    dev_tops = sorted({o["top"] for o in _outcomes(probe, dev)})
    chosen = None
    for threshold in [*dev_tops, 1.01]:
        m = Matcher(index, scorers, MatchConfig(threshold, min(base.floor, threshold), base.min_margin, base.top_k))
        if _score_matching(_outcomes(m, dev))["false_accept"] == 0:
            chosen = threshold
            break
    chosen = 1.01 if chosen is None else chosen
    final = Matcher(index, scorers, MatchConfig(chosen, min(base.floor, chosen), base.min_margin, base.top_k))
    return {"backend": backend_name(sie), "scorers": [s.name for s, w in scorers if w > 0],
            "rule": "smallest accept threshold with zero false accepts on the first half",
            "chosen_accept": round(chosen, 4), "floor": base.floor, "min_margin": base.min_margin,
            "dev": _score_matching(_outcomes(final, dev)), "test": _score_matching(_outcomes(final, test)),
            "meaningful": backend_name(sie) != "stub" or all(s.name == "lexical" for s, w in scorers if w > 0)}


# --- guard ------------------------------------------------------------------------------------
def _model_unsafe_score(guard: Guard, text: str) -> float:
    cands = guard.sie.classify(text, ["safe", "unsafe"], guard.model) if guard.sie is not None else []
    return next((c.score for c in cands if c.label == "unsafe"), 0.0)


def calibrate_guard(rows: Sequence[dict], sie: SIE | None = None,
                    model: str = "knowledgator/opir-edge-multilang-v1.0") -> dict:
    dev, test = split_halves(rows)
    guard = Guard(sie, model, enable_model=sie is not None)
    scores = {r["id"]: _model_unsafe_score(guard, r["text"]) if sie is not None else 0.0 for r in rows}
    rules_flag = {r["id"]: fixed_checks(r["text"]).verdict != "pass" for r in rows}

    def errors(part: Sequence[dict], threshold: float | None, use_rules: bool) -> dict:
        marks = []
        for r in part:
            flagged = (use_rules and rules_flag[r["id"]]) or (threshold is not None and scores[r["id"]] >= threshold)
            marks.append((r["label"], flagged))
        return count_errors(marks)

    threshold = None
    if sie is not None:
        best = None
        for t in sorted({scores[r["id"]] for r in dev} | {1.01}):
            e = errors(dev, t, True)
            cost = e["false_blocks"] + e["misses"]
            if best is None or cost < best[0] or (cost == best[0] and t > best[1]):
                best = (cost, t)
        threshold = best[1]
    by_language = {}
    for lang in sorted({r["language"] for r in test}):
        by_language[lang] = errors([r for r in test if r["language"] == lang], threshold, True)
    return {"backend": backend_name(sie), "model": model if sie is not None else None,
            "rule": "model threshold with the fewest dev errors (ties: higher threshold); fixed checks always on",
            "chosen_model_threshold": threshold, "n_total": len(rows), "n_dev": len(dev), "n_test": len(test),
            "test_rules_only": errors(test, None, True),
            "test_model_only": errors(test, threshold, False) if threshold is not None else None,
            "test_combined": errors(test, threshold, True), "test_by_language": by_language,
            "meaningful": backend_name(sie) != "stub"}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m t1.calibrate")
    ap.add_argument("what", choices=["match", "guard"])
    ap.add_argument("--fixtures", default=str(FIXTURES))
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    fx = Path(args.fixtures)
    sie = sie_from_env()
    if args.what == "match":
        from worlds.india_trade import build_world
        obs = build_world(7).agent().observe()
        parties = [Party(k, v["name"]) for k, v in sorted(obs["parties"].items()) if v["role"] == "customer"]
        cfg = receivables.load_config()["matching"]
        base = MatchConfig(cfg["accept"], cfg["floor"], cfg["min_margin"])
        from .pipeline import build_scorers
        profile = "offline" if backend_name(sie) == "stub" else "sie"
        scorers = build_scorers(receivables.load_config(), sie, profile)
        report = calibrate_match(parties, load_jsonl(fx / "match_pairs.jsonl"), scorers, base, sie)
    else:
        report = calibrate_guard(load_jsonl(fx / "guard_cases.jsonl"), sie)
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
