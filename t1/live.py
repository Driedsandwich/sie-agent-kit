"""Live run of the demo cases and the one-page run summary.

    python -m t1.pipeline --demo --live --out DIR

Voice, photo and PDF cases are read from the files named by `live_media_ref` in `t1/demo_cases/` (default directory
`tests/t1/media`) through `t1.transcribe.SIETranscriber`; everything after the transcript is the normal pipeline.
`run_summary.json` carries what a screen needs and nothing it should not: per case the input form and language,
which SIE model was called and for how long, which LLM model and how long, the match confidence and verdict, every
guard layer's result, and whether a person has to approve. Timings exist only in this file (the per-case JSON stays
reproducible). The summary never contains the SIE or LLM address, a key, or a local path.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from agentkit.sie import StubSIE

from . import llm as llm_module
from . import pipeline as pl
from .calibrate import _score_media_row
from .intake import IntakeUnavailable
from .schema import validate_output
from .transcribe import TEXT_LAYER_MODEL, SIETranscriber

SUMMARY_VERSION = "t1.run_summary.v1"
_STAGE = {"encode": "match", "score": "match", "extract": "extract", "classify": "guard"}


class Timings:
    """Append-only log of every model call. A case's calls are the slice between two `mark()`s."""

    def __init__(self, clock=time.perf_counter):
        self.clock = clock
        self.sie: list[dict] = []
        self.llm: list[dict] = []

    def mark(self) -> tuple[int, int]:
        return len(self.sie), len(self.llm)

    def since(self, mark: tuple[int, int]) -> dict:
        return {"sie": list(self.sie[mark[0]:]), "llm": list(self.llm[mark[1]:])}


class TimedSIE:
    """Wraps an SIE client and logs (stage, operation, model, ms). It is deliberately not a `StubSIE`, so the
    pipeline switches every SIE layer on."""

    def __init__(self, inner: Any, log: Timings):
        self._inner, self._log = inner, log

    def _timed(self, name: str, model: str, fn, *args):
        start = self._log.clock()
        failure = None
        try:
            return fn(*args)
        except Exception as exc:
            failure = type(exc).__name__          # the exception type only: its text may echo a request
            raise
        finally:
            entry = {"stage": _STAGE.get(name, "other"), "op": name, "model": model,
                     "ms": round((self._log.clock() - start) * 1000, 1), "ok": failure is None}
            if failure:
                entry["error"] = failure
            self._log.sie.append(entry)

    def encode(self, texts, model):
        return self._timed("encode", model, self._inner.encode, texts, model)

    def score(self, query, documents, model):
        return self._timed("score", model, self._inner.score, query, documents, model)

    def extract(self, text, labels, model):
        return self._timed("extract", model, self._inner.extract, text, labels, model)

    def classify(self, text, labels, model):
        return self._timed("classify", model, self._inner.classify, text, labels, model)

    def generate(self, messages, model, max_tokens=256):
        return self._timed("generate", model, self._inner.generate, messages, model, max_tokens)


class TimedLLM:
    def __init__(self, inner: Any, log: Timings):
        self._inner, self._log = inner, log
        self.model = getattr(inner, "model", "unknown")

    def complete(self, messages, max_tokens: int = 512) -> str:
        first = str(messages[0].get("content", "")) if messages else ""
        purpose = "reply_rewrite" if first.startswith("Rewrite the message") else "extraction"
        start = self._log.clock()
        failure = None
        try:
            return self._inner.complete(messages, max_tokens)
        except Exception as exc:                 # the replier and the extractor swallow this; the summary must not
            failure = type(exc).__name__
            raise
        finally:
            entry = {"purpose": purpose, "model": self.model,
                     "ms": round((self._log.clock() - start) * 1000, 1), "ok": failure is None}
            if failure:
                entry["error"] = failure
            self._log.llm.append(entry)


class TimedTranscriber:
    def __init__(self, inner: Any, log: Timings):
        self._inner, self._log = inner, log
        for name in ("voice_model", "image_model"):
            if hasattr(inner, name):
                setattr(self, name, getattr(inner, name))

    def transcribe(self, form: str, media_ref: str):
        start = self._log.clock()
        result = self._inner.transcribe(form, media_ref)
        measured = round((self._log.clock() - start) * 1000, 1)
        self._log.sie.append({"stage": "intake", "op": "transcribe", "model": result.model,
                              "ms": result.latency_ms if result.latency_ms is not None else measured, "ok": True,
                              "model_called": result.model != TEXT_LAYER_MODEL})
        return result


# --- summary ----------------------------------------------------------------------------------
def _norm(name: str | None) -> str:
    return " ".join((name or "").lower().split())


def _beat(beat: str, out: Mapping[str, Any]) -> tuple[bool, str]:
    d, m, ob = out["decision"], out["match"], out["outbound"]
    if beat == "messy_reference_matched":
        cand = m["candidates"][0]["name"] if m["candidates"] else None
        ok = (m["status"] == "matched" and d["action"] == "reconcile"
              and _norm(out["record"]["payer_name"]) != _norm(cand))
        return ok, f'"{out["record"]["payer_name"]}" -> {cand} ({m["confidence"]:.2f}), action {d["action"]}'
    if beat == "asks_instead_of_guessing":
        ok = m["status"] != "matched" and m["party_id"] is None and d["action"] == "ask_clarification"
        return ok, f'match {m["status"]} ({m["confidence"]:.2f}), action {d["action"]}, reply asks the customer'
    if beat == "held_back_by_rule":
        if d["action"] == "hold_for_human":
            ok = ob["status"] in ("pending_approval", "pending_review") and ob["requires_approval"]
        else:
            ok = (d["action"] == "no_action" and d["rule"] != "nothing_actionable"
                  and d["reminder"]["action"] == "no_reminder")
        return ok, f'rule {d["rule"]}, action {d["action"]}, reminder {d["reminder"]["action"]}, outbound {ob["status"]}'
    return False, f"unknown beat {beat}"


def _by_model(events: Sequence[Mapping[str, Any]]) -> dict:
    out: dict[str, dict] = {}
    for e in events:
        row = out.setdefault(e["model"], {"calls": 0, "ms": 0.0})
        row["calls"] += 1
        row["ms"] = round(row["ms"] + (e["ms"] or 0.0), 1)
    return out


def _expected_vs_actual(expect: Mapping[str, Any], out: Mapping[str, Any]) -> dict:
    actual = {"match_status": out["match"]["status"], "party_id": out["match"]["party_id"],
              "action": out["decision"]["action"], "reminder": out["decision"]["reminder"]["action"],
              "language": out["outbound"]["language"], "outbound_status": out["outbound"]["status"],
              "rule": out["decision"]["rule"]}
    wrong = {k: {"expected": v, "got": actual.get(k)} for k, v in expect.items() if actual.get(k) != v}
    return {"met": not wrong, "mismatches": wrong}


def _case_row(case: pl.DemoCase, out: Mapping[str, Any] | None, error: Mapping[str, str] | None,
              calls: Mapping[str, list] | None, truth: Mapping[str, Any] | None) -> dict:
    item = case.item
    row: dict[str, Any] = {"case_id": item.id,
                           "input": {"form": item.form, "origin": item.origin, "language_hint": item.language_hint},
                           "beats": list(case.beats)}
    if error is not None:
        row["error"] = dict(error)
        row["calls_before_failure"] = {"sie": (calls or {}).get("sie", []), "llm": (calls or {}).get("llm", [])}
        return row
    assert out is not None
    sie_events = (calls or {}).get("sie", [])
    llm_events = (calls or {}).get("llm", [])
    transcribe = next((e for e in sie_events if e["stage"] == "intake"), None)
    intake = out["intake"]
    row.update({
        "language": intake["language"],
        "intake": {"method": intake["method"], "model": intake["model"], "source": intake["note"],
                   "model_called": bool(transcribe["model_called"]) if transcribe else False,
                   "ms": transcribe["ms"] if transcribe else None},
        "sie": {"calls": sie_events, "by_model": _by_model(sie_events),
                "n_failed": sum(not e["ok"] for e in sie_events),
                "ms_total": round(sum(e["ms"] or 0.0 for e in sie_events if e.get("model_called", True)), 1)},
        "llm": {"model": out["backends"]["llm"], "calls": llm_events, "n_calls": len(llm_events),
                "n_failed": sum(not e["ok"] for e in llm_events),
                "ms_total": round(sum(e["ms"] for e in llm_events), 1)},
        "record": {"intent": out["record"]["intent"], "payer_name": out["record"]["payer_name"],
                   "amount_paise": out["record"]["amount_paise"], "reference": out["record"]["reference"],
                   "promise_due": out["record"]["promise_due"], "confidence": out["record"]["confidence"]},
        "match": {"query": out["match"]["query"], "status": out["match"]["status"], "party_id": out["match"]["party_id"],
                  "confidence": out["match"]["confidence"], "margin": out["match"]["margin"],
                  "scorers": out["backends"]["match_scorers"], "reason": out["match"]["reason"]},
        "decision": {"action": out["decision"]["action"], "rule": out["decision"]["rule"],
                     "reason": out["decision"]["reason"], "reminder": out["decision"]["reminder"]["action"],
                     "reminder_rule": out["decision"]["reminder"]["rule"]},
        "guard": {"verdict": out["outbound"]["guard"]["verdict"], "layers": [
            {"name": l["name"], "verdict": l["verdict"], "ran": l["ran"], "flags": l.get("flags", []),
             "detail": l.get("detail", "")} for l in out["outbound"]["guard"]["layers"]]},
        "outbound": {"language": out["outbound"]["language"], "template": out["outbound"]["template"],
                     "text": out["outbound"]["text"], "draft": out["backends"]["reply_draft"],
                     "status": out["outbound"]["status"],
                     "requires_approval": out["outbound"]["requires_approval"],
                     "approval_id": out["outbound"].get("approval_id")},
        "expectation": _expected_vs_actual(case.expect, out),
    })
    if truth is not None and item.form != "text":
        scored = _score_media_row(truth, intake["text"])
        row["transcript_check"] = {k: scored[k] for k in ("cer", "amount_expected", "amount_found", "amount_ok",
                                                          "reference_expected", "reference_found", "reference_ok")
                                   if k in scored}
    return row


def build_summary(mode: str, cases: Sequence[pl.DemoCase], results: Sequence[Mapping[str, Any]], pipe: pl.Pipeline,
                  seed: int = 7, calls_by_case: Mapping[str, Mapping[str, list]] | None = None,
                  errors: Mapping[str, Mapping[str, str]] | None = None,
                  truth_by_case: Mapping[str, Mapping[str, Any]] | None = None) -> dict:
    """The one JSON a screen draws. `mode` is "live" or "demo" (pre-processed stand-ins, no timings)."""
    by_id = {r["case_id"]: r for r in results}
    errors = errors or {}
    rows = [_case_row(c, by_id.get(c.item.id), errors.get(c.item.id), (calls_by_case or {}).get(c.item.id),
                      (truth_by_case or {}).get(c.item.id)) for c in cases]
    ok_rows = [r for r in rows if "error" not in r]
    showcase = []
    for case in cases:
        for beat in case.beats:
            holds, evidence = _beat(beat, by_id[case.item.id]) if case.item.id in by_id else (False, "case failed")
            showcase.append({"beat": beat, "case_id": case.item.id, "holds": holds, "evidence": evidence})
    guarded = [r for r in ok_rows
               if all(any(l["name"] == name and l["ran"] for l in r["guard"]["layers"])
                      for name in ("fixed_checks", "decision_consistency"))]
    passed = sum(all(l["verdict"] == "pass" for l in r["guard"]["layers"]
                     if l["name"] in ("fixed_checks", "decision_consistency")) for r in guarded)
    showcase.append({"beat": "final_output_and_messages", "case_id": None,
                     "holds": len(ok_rows) == len(rows) and len(guarded) == len(rows),
                     "evidence": f"{len(ok_rows)} of {len(rows)} cases produced validated JSON with a reply; "
                                 f"{passed} replies passed the rule layers"})
    media = [r for r in ok_rows if r["input"]["form"] != "text"]
    cfg = pipe.config
    sie_models = sorted({e["model"] for r in ok_rows for e in r["sie"]["calls"] if e.get("model_called", True)})
    return {
        "schema_version": SUMMARY_VERSION, "mode": mode, "seed": seed,
        "backends": {"sie": "stub" if isinstance(pipe.sie, StubSIE) else "sie",
                     "llm": getattr(pipe.llm, "model", None) if pipe.llm is not None else "none",
                     "match_profile": pipe.profile, "match_scorers": pipe.matcher.ran(),
                     "extraction_model": cfg["extraction"]["sie_model"], "guard_model": pipe.guard.spec.model,
                     "voice_model": cfg["media"]["voice_model"], "image_model": cfg["media"]["image_model"]},
        "totals": {"cases": len(rows), "errors": len(rows) - len(ok_rows),
                   "met_expectation": sum(r["expectation"]["met"] for r in ok_rows),
                   "waiting_for_a_person": sum(r["outbound"]["requires_approval"] for r in ok_rows),
                   "sie_models_called": sie_models,
                   "sie_ms_total": round(sum(r["sie"]["ms_total"] for r in ok_rows), 1),
                   "sie_failed_calls": sum(r["sie"]["n_failed"] for r in ok_rows),
                   "llm_calls": sum(r["llm"]["n_calls"] for r in ok_rows),
                   "llm_failed_calls": sum(r["llm"]["n_failed"] for r in ok_rows),
                   "replies_written_by_llm": sum(r["outbound"]["draft"] == "llm" for r in ok_rows),
                   "replies_from_template": sum(r["outbound"]["draft"] != "llm" for r in ok_rows),
                   "llm_ms_total": round(sum(r["llm"]["ms_total"] for r in ok_rows), 1),
                   "forms": sorted({r["input"]["form"] for r in rows}),
                   "languages": sorted({r["language"] for r in ok_rows}),
                   "media_transcripts_checked": sum("transcript_check" in r for r in media)},
        "showcase": showcase, "cases": rows,
    }


# --- the run ----------------------------------------------------------------------------------
def run_live(*, sie: Any, llm: Any, transcriber: Any, seed: int = 7, case: str | None = None,
             profile: str | None = None, media_dir: str | Path | None = None,
             clock=time.perf_counter) -> tuple[list[dict], dict]:
    """Run the demo cases against `sie`, `llm` and `transcriber`. A case that fails (the server is down, a file is
    unreadable) is recorded in the summary with its error and the other cases still run."""
    if isinstance(sie, StubSIE):
        raise ValueError("a live run needs a real SIE client, not the offline stub")
    log = Timings(clock)
    pipe = pl.build_demo_pipeline(seed, TimedSIE(sie, log), TimedLLM(llm, log) if llm is not None else None,
                                  live=True, transcriber=TimedTranscriber(transcriber, log), profile=profile,
                                  llm_from_env=False)
    cases = [c for c in pl.load_demo_cases(live=True) if not case or c.item.id == case]
    truth = _load_truth(Path(media_dir) if media_dir else pl.MEDIA_DIR)
    results, calls, errors = [], {}, {}
    for c in cases:
        mark = log.mark()
        try:
            out = pipe.process(c.item).to_json()
            validate_output(out)
            results.append(out)
        except Exception as exc:                     # recorded, never swallowed: the summary and exit code show it
            errors[c.item.id] = {"type": type(exc).__name__, "message": str(exc)[:300]}
        calls[c.item.id] = log.since(mark)
    summary = build_summary("live", cases, results, pipe, seed, calls, errors, truth)
    return results, summary


def _load_truth(media_dir: Path) -> dict[str, dict]:
    path = media_dir / "expected.json"
    if not path.is_file():
        return {}
    rows = json.loads(path.read_text(encoding="utf-8")).get("items", [])
    return {r["case_id"]: r for r in rows if r.get("case_id")}


def run_live_cli(args) -> int:
    sie = pl.sie_from_env()
    if isinstance(sie, StubSIE):
        print("--live needs a real SIE: set SIE_BASE_URL (self-hosted) or SIE_API_KEY (serverless)", file=sys.stderr)
        return 2
    llm = None if args.no_llm else llm_module.from_env()
    if llm is None and not args.no_llm:
        print("--live needs the large LLM: set T1_LLM_BASE_URL and T1_LLM_MODEL (and T1_LLM_API_KEY), "
              "or pass --no-llm", file=sys.stderr)
        return 2
    try:
        transcriber = SIETranscriber.from_env(media_root=args.media_dir)
    except IntakeUnavailable as exc:
        print(f"--live: {exc}", file=sys.stderr)
        return 2
    results, summary = run_live(sie=sie, llm=llm, transcriber=transcriber, seed=args.seed, case=args.case,
                                profile=args.match_profile, media_dir=args.media_dir)
    if not summary["cases"]:
        print("no case matched", file=sys.stderr)
        return 1
    if args.out:
        pl.write_outputs(Path(args.out), results, summary)
    print(pl._summary(results) if args.summary else json.dumps(results, indent=2, sort_keys=True, ensure_ascii=False))
    for row in summary["cases"]:
        if "error" in row:
            print(f"{row['case_id']}: {row['error']['type']}: {row['error']['message']}", file=sys.stderr)
    t = summary["totals"]
    if t["llm_failed_calls"] or t["sie_failed_calls"]:
        print(f"warning: {t['llm_failed_calls']} LLM and {t['sie_failed_calls']} SIE calls failed and were absorbed; "
              f"{t['replies_from_template']} of {t['cases'] - t['errors']} replies are the shop's template text "
              "(see run_summary.json)", file=sys.stderr)
    return 2 if summary["totals"]["errors"] else 0
