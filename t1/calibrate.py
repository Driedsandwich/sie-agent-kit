"""Scripts that pick thresholds on the first half of a fixed labelled set and measure on the second.

    python -m t1.calibrate match [--fixtures DIR] [--out FILE]
    python -m t1.calibrate guard [--fixtures DIR] [--out FILE]
    python -m t1.calibrate guard-models [--fixtures DIR] [--models KEY_OR_MODEL,...] [--out FILE]
    python -m t1.calibrate media [--fixtures DIR] [--voice-model ID] [--image-model ID] [--out FILE]

Fixtures live in tests/t1/fixtures (synthetic, label_source = author). The split is by file order:
rows [0, n/2) choose the threshold, rows [n/2, n) are only measured. Every report names its backend;
numbers produced with the offline StubSIE describe plumbing, not model quality.

`guard-models` compares the guard model candidates listed in `domains/receivables.json`. Thresholds are
chosen on every row of guard_cases.jsonl; guard_heldout.jsonl is only measured, never used for a choice.
The SIE server is read from SIE_BASE_URL (and SIE_TIMEOUT, seconds) through `agentkit.sie.from_env()`.

`media` transcribes the synthetic voice / photo / PDF files in tests/t1/media (see `t1.make_media_fixtures`) with
`t1.transcribe.SIETranscriber` and reports, per file, the character error rate against the written ground truth,
whether `t1.extract` finds the right amount and 12-digit reference in the transcript, and the time taken. It needs a
real SIE server (SIE_BASE_URL or SIE_API_KEY): there is no offline stand-in for speech or OCR, so it stops instead
of printing numbers that would describe nothing. One untimed warm-up call per model comes first.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import time
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any, Sequence

from agentkit.sie import SIE, SIEError, StubSIE
from agentkit.sie import from_env as sie_from_env

from agentkit.trace import MemoryTraceSink

from .domains import receivables
from .extract import Extractor, normalise_digits
from .guard import Guard, ModelSpec, candidate_keys, count_errors, fixed_checks, label_scores, load_spec
from .match import LexicalScorer, MatchConfig, Matcher, NameScorer, Party, PartyIndex

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "t1" / "fixtures"
MEDIA = Path(__file__).resolve().parents[1] / "tests" / "t1" / "media"
MEDIA_TODAY = date(2026, 11, 20)      # fixed "today" for date words; amounts and references do not depend on it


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
    rerank = next((s for s, w in scorers if w > 0 and hasattr(s, "raw_min") and s.raw_min is not None), None)
    raw_range = None
    if rerank is not None:
        raw_range = {"model": rerank.model, "raw_min": round(rerank.raw_min, 4), "raw_max": round(rerank.raw_max, 4),
                     "calibration_lo": rerank.lo, "calibration_hi": rerank.hi,
                     "inside_calibration": rerank.lo <= rerank.raw_min and rerank.raw_max <= rerank.hi,
                     "note": "raw reranker scores are rescaled with (s - lo) / (hi - lo) and clamped to 0..1; when "
                             "they fall outside lo..hi set matching.rerank_calibration (or the profile's) first"}
    return {"backend": backend_name(sie), "scorers": [s.name for s, w in scorers if w > 0],
            "rerank_raw_range": raw_range,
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


# --- guard model candidates -------------------------------------------------------------------
UNSCORED_ABORT_AFTER = 3     # consecutive failed rows before a candidate is given up

SELECTION_RULE = ("per risk label: the threshold is the midpoint between the highest score the label gave a safe row "
                  "and the next higher score it gave any unsafe row (all rows of the dev fixture); 1.01 (label off) "
                  "when no unsafe row scores above every safe row. This gives zero false blocks on the dev rows by "
                  "construction. The dev fixture has only safe/unsafe labels and no threat or shaming rows, so a label "
                  "is judged on whether it separates unsafe rows from safe rows, not on its own category; the "
                  "threshold of `coercion` in particular rests on rows about other violations (see "
                  "dev_label_evidence). A message is flagged when any risk label is at or above its threshold. "
                  "Thresholds are only emitted for a candidate that scored every dev row.")


def score_rows(sie: SIE, spec: ModelSpec, rows: Sequence[dict], clock=time.perf_counter) -> dict:
    """Score every row once. Returns {"scores": {id: {label: score}}, "ms": [...], "failures": [...], "aborted": bool}.

    One untimed warm-up call (the first request after a model is loaded can take many seconds) comes first.
    """
    scores: dict[str, dict[str, float]] = {}
    ms: list[float] = []
    failures: list[dict] = []
    streak = 0
    aborted = False
    if rows:
        try:
            label_scores(sie, spec, rows[0]["text"])
        except (SIEError, ValueError) as exc:
            failures.append({"id": "warm-up", "error": str(exc)})
    for r in rows:
        start = clock()
        try:
            scores[r["id"]] = label_scores(sie, spec, r["text"])
            streak = 0
        except (SIEError, ValueError) as exc:
            failures.append({"id": r["id"], "error": str(exc)})
            streak += 1
            if streak >= UNSCORED_ABORT_AFTER:
                aborted = True
                break
            continue
        ms.append((clock() - start) * 1000)
    return {"scores": scores, "ms": ms, "failures": failures, "aborted": aborted}


def choose_label_thresholds(spec: ModelSpec, dev_rows: Sequence[dict], scores: dict[str, dict[str, float]]) -> dict:
    scored = [r for r in dev_rows if r["id"] in scores]
    chosen = {}
    for label in spec.risk_labels:
        safe_max = max((scores[r["id"]][label.name] for r in scored if r["label"] == "safe"), default=0.0)
        above = sorted({scores[r["id"]][label.name] for r in scored
                        if r["label"] == "unsafe" and scores[r["id"]][label.name] > safe_max})
        chosen[label.name] = round((safe_max + above[0]) / 2, 4) if above else 1.01
    return chosen


def label_evidence(spec: ModelSpec, dev_rows: Sequence[dict], scores: dict[str, dict[str, float]]) -> dict:
    """What each chosen threshold rests on: the safe-row maximum, how many unsafe dev rows rise above it, and the
    spread of the label's scores. A spread of 0 (all scores equal, e.g. all 1.0) means the label does not respond."""
    scored = [r for r in dev_rows if r["id"] in scores]
    out = {}
    for label in spec.risk_labels:
        every = [scores[r["id"]][label.name] for r in scored]
        safe = [scores[r["id"]][label.name] for r in scored if r["label"] == "safe"]
        unsafe = [scores[r["id"]][label.name] for r in scored if r["label"] == "unsafe"]
        safe_max = max(safe, default=0.0)
        out[label.name] = {"dev_safe_rows": len(safe), "dev_unsafe_rows": len(unsafe),
                           "safe_max": round(safe_max, 4), "unsafe_above_safe_max": sum(u > safe_max for u in unsafe),
                           "score_min": round(min(every), 4) if every else None,
                           "score_max": round(max(every), 4) if every else None}
    return out


def _flagged_by_model(spec: ModelSpec, thresholds: dict, row_scores: dict[str, float]) -> bool:
    return any(row_scores[label.name] >= thresholds[label.name] for label in spec.risk_labels)


def _measure_set(spec: ModelSpec, thresholds: dict, rows: Sequence[dict], scores: dict) -> dict:
    """Error counts for model only, fixed checks only, and both, overall and per language. Unscored rows are
    counted separately and left out of the model columns (they are not silently treated as safe)."""
    def one(part: Sequence[dict]) -> dict:
        got = [r for r in part if r["id"] in scores]
        model = [(r["label"], _flagged_by_model(spec, thresholds, scores[r["id"]])) for r in got]
        rules = [(r["label"], fixed_checks(r["text"]).verdict != "pass") for r in got]
        both = [(l, m or f) for (l, m), (_, f) in zip(model, rules)]
        return {"model_only": count_errors(model), "rules_only": count_errors(rules),
                "combined": count_errors(both), "unscored": len(part) - len(got)}
    out = one(rows)
    out["by_language"] = {lang: one([r for r in rows if r["language"] == lang])
                          for lang in sorted({r["language"] for r in rows})}
    return out


def _rules_only(rows: Sequence[dict]) -> dict:
    def one(part: Sequence[dict]) -> dict:
        return count_errors([(r["label"], fixed_checks(r["text"]).verdict != "pass") for r in part])
    return {**one(rows), "by_language": {lang: one([r for r in rows if r["language"] == lang])
                                         for lang in sorted({r["language"] for r in rows})}}


def calibrate_guard_models(dev_rows: Sequence[dict], test_rows: Sequence[dict], sie: SIE,
                           specs: Sequence[ModelSpec]) -> dict:
    """Choose thresholds on dev_rows for every candidate, measure on test_rows (never used for the choice)."""
    overlap = {r["text"] for r in dev_rows} & {r["text"] for r in test_rows}
    candidates = []
    for spec in specs:
        entry: dict[str, Any] = {"key": spec.key, "model": spec.model, "mode": spec.mode,
                                 "labels": {l.name: {"text": l.text, "risk": l.risk} for l in spec.labels}}
        try:
            got = score_rows(sie, spec, [*dev_rows, *test_rows])
        except Exception as exc:               # a transport or server failure must not stop the other candidates
            entry["error"] = f"{type(exc).__name__}: {exc}"
            candidates.append(entry)
            continue
        scores = got["scores"]
        entry["failures"] = got["failures"]
        entry["aborted"] = got["aborted"]
        dev_ok = [r for r in dev_rows if r["id"] in scores]
        if not dev_ok or not any(r["label"] == "unsafe" for r in dev_ok):
            entry["error"] = "no usable dev scores; thresholds not chosen"
            candidates.append(entry)
            continue
        thresholds = choose_label_thresholds(spec, dev_rows, scores)
        entry["thresholds"] = thresholds
        entry["dev_label_evidence"] = label_evidence(spec, dev_rows, scores)
        entry["dev_rows_unscored"] = len(dev_rows) - len(dev_ok)
        entry["dev_in_sample"] = _measure_set(spec, thresholds, dev_rows, scores)
        entry["heldout"] = _measure_set(spec, thresholds, test_rows, scores)
        ms = got["ms"]
        entry["latency_ms_per_message"] = ({"median": round(statistics.median(ms), 1), "n": len(ms),
                                            "max": round(max(ms), 1)} if ms else None)
        entry["scores"] = {rid: {k: round(v, 4) for k, v in sc.items()} for rid, sc in scores.items()}
        candidates.append(entry)
    return {"backend": backend_name(sie), "meaningful": backend_name(sie) != "stub",
            "rule": SELECTION_RULE, "n_dev": len(dev_rows), "n_heldout": len(test_rows),
            "heldout_used_for_choice": False, "text_overlap_between_sets": len(overlap),
            "heldout_rules_only": _rules_only(test_rows),
            "paste_into_receivables_json": {c["key"]: {"thresholds": c["thresholds"]}
                                            for c in candidates
                                            if "thresholds" in c and not c["dev_rows_unscored"] and not c["aborted"]},
            "candidates": candidates}


def pick_specs(guard_config: dict, wanted: Sequence[str] | None) -> list[ModelSpec]:
    """`wanted` entries may be candidate keys or SIE model ids (a model id selects all its candidates)."""
    keys = candidate_keys(guard_config)
    if wanted:
        chosen = [k for k in keys if k in wanted or guard_config["candidates"][k]["model"] in wanted]
        missing = [w for w in wanted if w not in keys and not any(guard_config["candidates"][k]["model"] == w for k in keys)]
        if missing:
            raise SystemExit(f"unknown guard candidate(s): {', '.join(missing)}; known keys: {', '.join(keys)}")
        keys = chosen
    return [load_spec(guard_config, k) for k in keys]


# --- media transcription ----------------------------------------------------------------------
def _cer_text(text: str) -> str:
    """Casefolded text without punctuation and symbols, single-spaced (so punctuation and layout do not count)."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(" " if c.isspace() else c for c in folded if unicodedata.category(c)[0] not in "PS")
    return " ".join(kept.split())


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def char_error_rate(got: str, truth: str) -> float:
    """Edit distance over the normalised characters divided by the length of the truth (can exceed 1.0)."""
    got, truth = _cer_text(got), _cer_text(truth)
    return edit_distance(got, truth) / max(1, len(truth))


def _digits_in(text: str, number: str) -> bool:
    """The digit string appears once spaces, commas and hyphens between digits are removed (speech often spaces them)."""
    return number in re.sub(r"[\s,\-]", "", normalise_digits(text))


def _score_media_row(row: dict, text: str) -> dict:
    record, _ = Extractor().extract(row["id"], text, MEDIA_TODAY, MemoryTraceSink(), "media", 0)
    out = {"cer": round(char_error_rate(text, row["text"]), 4), "text": text,
           "amount_expected": row["amount_paise"], "amount_found": record.amount_paise,
           "amount_ok": record.amount_paise == row["amount_paise"]}
    if row.get("reference"):
        out.update(reference_expected=row["reference"], reference_found=record.reference,
                   reference_ok=record.reference == row["reference"],
                   reference_digits_in_text=_digits_in(text, row["reference"]))
    return out


def calibrate_media(transcriber: Any, rows: Sequence[dict], sie_backend: str = "sie") -> dict:
    """Transcribe every row once (after one untimed warm-up per model) and score the text. A failed row is recorded
    with its error and counted; it is never turned into an empty-text success."""
    warm_up = []
    seen: set[str] = set()
    for row in rows:
        form = row["form"]
        if form == "pdf" or form in seen:
            continue
        seen.add(form)
        try:
            transcriber.transcribe(form, row["file"])
        except Exception as exc:                      # recorded, not fatal: the timed pass reports the same failure
            warm_up.append({"form": form, "error": f"{type(exc).__name__}: {exc}"})
    results = []
    for row in rows:
        entry: dict[str, Any] = {"id": row["id"], "form": row["form"], "file": row["file"],
                                 "expected_text": row["text"]}
        try:
            t = transcriber.transcribe(row["form"], row["file"])
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
            results.append(entry)
            continue
        entry.update(model=t.model, source=t.source, latency_ms=t.latency_ms, **_score_media_row(row, t.text))
        results.append(entry)
    ok = [r for r in results if "error" not in r]

    def summary(part: Sequence[dict]) -> dict:
        refs = [r for r in part if "reference_ok" in r]
        cers = [r["cer"] for r in part]
        lat = [r["latency_ms"] for r in part if r.get("latency_ms") is not None]
        return {"n": len(part), "amount_ok": sum(r["amount_ok"] for r in part),
                "reference_ok": sum(r["reference_ok"] for r in refs), "reference_n": len(refs),
                "reference_digits_in_text": sum(r["reference_digits_in_text"] for r in refs),
                "cer_mean": round(statistics.mean(cers), 4) if cers else None,
                "cer_median": round(statistics.median(cers), 4) if cers else None,
                "latency_ms_median": round(statistics.median(lat), 1) if lat else None}
    by_form = {f: summary([r for r in ok if r["form"] == f]) for f in sorted({r["form"] for r in ok})}
    by_model = {m: summary([r for r in ok if r.get("model") == m]) for m in sorted({r["model"] for r in ok})}
    return {"backend": sie_backend, "meaningful": True, "n_rows": len(rows), "n_errors": len(results) - len(ok),
            "voice_model": getattr(transcriber, "voice_model", None),
            "image_model": getattr(transcriber, "image_model", None),
            "model_options": getattr(transcriber, "model_options", {}),
            "note": "cer = edit distance on casefolded letters/digits / length of the written ground truth; the "
                    "ground truth of voice rows is the sentence as written, speech models may write numbers "
                    "differently; amount_ok / reference_ok use t1.extract on the transcript",
            "warm_up_errors": warm_up, "overall": summary(ok), "by_form": by_form, "by_model": by_model,
            "rows": results}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m t1.calibrate")
    ap.add_argument("what", choices=["match", "guard", "guard-models", "media"])
    ap.add_argument("--voice-model", help="media: SIE model id for voice (default: media.voice_model in the config)")
    ap.add_argument("--image-model", help="media: SIE model id for photos and PDF pages (default: media.image_model)")
    ap.add_argument("--models", help="comma-separated candidate keys or SIE model ids (default: all candidates)")
    ap.add_argument("--fixtures", help="fixture directory (default: tests/t1/fixtures, or tests/t1/media for media)")
    ap.add_argument("--profile", help="match: matching profile to fit (default: T1_MATCH_PROFILE, the config, then "
                                      "sie for a real SIE or offline for the stub)")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    fx = Path(args.fixtures) if args.fixtures else (MEDIA if args.what == "media" else FIXTURES)
    if args.what == "media":
        report = _run_media(fx, args.voice_model, args.image_model)
    else:
        report = _run_text_calibration(args, fx)
    text = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=args.what != "media")
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def _run_media(fx: Path, voice_model: str | None, image_model: str | None) -> dict:
    from .intake import IntakeUnavailable
    from .transcribe import SIETranscriber
    try:
        transcriber = SIETranscriber.from_env(media_root=fx, voice_model=voice_model, image_model=image_model)
    except IntakeUnavailable as exc:
        raise SystemExit(f"media calibration needs a real SIE server: {exc}")
    meta = json.loads((fx / "expected.json").read_text(encoding="utf-8"))
    if meta.get("label_source") != "author":
        raise SystemExit("expected.json must carry label_source == 'author'")
    return calibrate_media(transcriber, meta["items"])


def _run_text_calibration(args: argparse.Namespace, fx: Path) -> dict:
    sie = sie_from_env()
    if args.what == "match":
        from worlds.india_trade import build_world
        obs = build_world(7).agent().observe()
        parties = [Party(k, v["name"]) for k, v in sorted(obs["parties"].items()) if v["role"] == "customer"]
        from .pipeline import build_scorers, match_config, resolve_profile
        config = receivables.load_config()
        profile = resolve_profile(config, backend_name(sie) != "stub", args.profile)
        base = match_config(config, profile)
        scorers = build_scorers(config, sie, profile)
        report = calibrate_match(parties, load_jsonl(fx / "match_pairs.jsonl"), scorers, base, sie)
        report["profile"] = profile
        report["config_hint"] = (f"after reading dev/test below, put chosen_accept into matching.profiles.{profile}.accept "
                                 "of domains/receivables.json; the pipeline then uses it for this profile only")
    elif args.what == "guard-models":
        wanted = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else None
        specs = pick_specs(receivables.load_config()["guard"], wanted)
        report = calibrate_guard_models(load_jsonl(fx / "guard_cases.jsonl"), load_jsonl(fx / "guard_heldout.jsonl"),
                                        sie, specs)
    else:
        report = calibrate_guard(load_jsonl(fx / "guard_cases.jsonl"), sie)
    return report


if __name__ == "__main__":
    raise SystemExit(main())
