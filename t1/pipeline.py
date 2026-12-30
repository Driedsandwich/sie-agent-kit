"""One pipe: intake -> extract -> match -> decide (rules) -> reply (guard + approval gate).

    python -m t1.pipeline --demo [--out DIR] [--summary] [--case ID] [--seed 7]
    python -m t1.pipeline --demo --live --out DIR      # real SIE + real LLM; voice / photo / PDF are transcribed

Only `world.agent().observe()` is read from the synthetic world. The per-case JSON contains no wall-clock
time and no measured latency, so two runs with the same seed print identical JSON. With `--out`, a
`run_summary.json` is written next to the case files; timings (live runs only) appear there and nowhere else.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from agentkit.sie import SIE, StubSIE
from agentkit.sie import from_env as sie_from_env
from agentkit.trace import Candidate, MemoryTraceSink, TraceEvent, json_value

from . import llm as llm_module
from .domains import receivables
from .extract import Extractor
from .guard import Guard, load_spec
from .intake import Intake, PreprocessedStore
from .ledger import Ledger
from .match import (LexicalScorer, MatchConfig, Matcher, PartyIndex, SieEmbedScorer,
                    SieRerankScorer)
from .reply import Outbox, Replier, pick_template
from .rules import RuleEngine
from .schema import (SCHEMA_VERSION, Decision, ExtractedRecord, InputItem, MatchResult,
                     ReminderDecision, T1Output, validate_output)

DEMO_DIR = Path(__file__).with_name("demo_cases")
_TRACE_KEYS = ("step", "kind", "task", "model", "chosen", "confidence", "escalated", "reason", "extra")


def _backend_name(sie: SIE | None) -> str:
    return "none" if sie is None else ("stub" if isinstance(sie, StubSIE) else "sie")


PROFILE_ENV = "T1_MATCH_PROFILE"


def resolve_profile(config: Mapping[str, Any], sie_is_real: bool, explicit: str | None = None) -> str:
    """Which `matching.profiles` entry to use. Order: the `explicit` argument, the T1_MATCH_PROFILE environment
    variable, `matching.profile` in the domain config, then "sie" for a real SIE and "offline" otherwise.
    One function, so the pipeline and `t1.calibrate` always pick the same weights."""
    m = config["matching"]
    name = explicit or os.environ.get(PROFILE_ENV) or m.get("profile") or ("sie" if sie_is_real else "offline")
    if name not in m["profiles"]:
        raise ValueError(f"unknown match profile {name!r}; choose one of {sorted(m['profiles'])}")
    return name


def match_config(config: Mapping[str, Any], profile: str) -> MatchConfig:
    """Thresholds: the profile's own `accept` / `floor` / `min_margin` when it has them, else the shared ones.
    A profile that adds a scorer needs its own `accept` (see `python -m t1.calibrate match`)."""
    m = config["matching"]
    p = m["profiles"][profile]
    return MatchConfig(p.get("accept", m["accept"]), p.get("floor", m["floor"]), p.get("min_margin", m["min_margin"]))


def build_scorers(config: Mapping[str, Any], sie: SIE, profile: str) -> list:
    """Scorers and weights for a profile; shared with t1.calibrate so thresholds are fitted on what runs.

    A profile may carry `rerank_model` and `rerank_calibration` to override the shared ones: the reranker, and
    the raw-score range that is rescaled to 0..1."""
    m = config["matching"]
    weights = m["profiles"][profile]
    scorers = [(LexicalScorer(), weights.get("lexical", 0.0))]
    if weights.get("sie_embed", 0.0) > 0:
        scorers.append((SieEmbedScorer(sie, m["models"]["embed"]), weights["sie_embed"]))
    if weights.get("sie_rerank", 0.0) > 0:
        cal = weights.get("rerank_calibration", m["rerank_calibration"])
        scorers.append((SieRerankScorer(sie, weights.get("rerank_model", m["models"]["rerank"]),
                                        cal["lo"], cal["hi"]), weights["sie_rerank"]))
    return scorers


class Pipeline:
    def __init__(self, observation: Mapping[str, Any], overlay: Mapping[str, Any] | None = None, *,
                 sie: SIE | None = None, llm: Any = None, store: PreprocessedStore | None = None,
                 transcriber: Any = None, config: Mapping[str, Any] | None = None, profile: str | None = None):
        self.config = dict(config or receivables.load_config())
        self.sie = sie if sie is not None else StubSIE()
        self.llm = llm
        self.sie_is_real = not isinstance(self.sie, StubSIE)
        self.profile = resolve_profile(self.config, self.sie_is_real, profile)
        self.ledger = Ledger.from_observation(observation, overlay, self.config["party_role"])
        self.intake = Intake(store, transcriber)
        ext = self.config["extraction"]
        self.extractor = Extractor(self.sie, ext["sie_model"], llm, ext["min_confidence"], ext["span_threshold"])
        self.engine = RuleEngine(self.config)
        g = self.config["guard"]
        self.guard = Guard(self.sie, on_model_block=g["on_model_block"], spec=load_spec(g))
        self.outbox = Outbox()
        self.replier = Replier(self.guard, self.outbox, llm)
        self.sink = MemoryTraceSink()
        self.matcher = self._build_matcher()

    def _build_matcher(self) -> Matcher:
        return Matcher(PartyIndex(self.ledger.party_index_parties()),
                       build_scorers(self.config, self.sie, self.profile), match_config(self.config, self.profile))

    # -- trace helper --------------------------------------------------------------------------
    def _emit(self, run_id: str, step: int, kind: str, task: str, *, chosen: str | None, reason: str,
              model: str | None = None, confidence: float | None = None, candidates=(), extra=None) -> int:
        self.sink.emit(TraceEvent(run_id=run_id, step=step, kind=kind, task=task, model=model, chosen=chosen,
                                  confidence=confidence, reason=reason, candidates=tuple(candidates),
                                  extra=dict(extra or {})))
        return step + 1

    def process(self, item: InputItem) -> T1Output:
        run_id = f"t1-{item.id}"
        step = 0
        today = self.ledger.today

        info = self.intake.read(item)
        step = self._emit(run_id, step, "tool_call", "intake", chosen=info.method, model=info.model,
                          reason=f"{item.form} read as {info.language} text via {info.method}"
                                 + (f" (processed {info.processed_at})" if info.processed_at else ""))

        if not self.extractor.use_sie:
            step = self._emit(run_id, step, "rule", "extract_sie_layer", chosen="skipped",
                              reason="SIE span extraction skipped: backend is " + _backend_name(self.sie)
                                     + "; fixed-form readers decide")
        record, step = self.extractor.extract(item.id, info.text, today, self.sink, run_id, step)

        match = self.matcher.match(record.payer_name)
        scorers = self.matcher.ran()
        step = self._emit(run_id, step, "small_model" if any(s.startswith("sie") for s in scorers) else "rule",
                          "match_party", chosen=match.party_id or match.status, confidence=match.confidence,
                          reason=match.reason, candidates=[_cand(c) for c in match.candidates],
                          extra={"status": match.status, "scorers": scorers})

        facts, basis, inv = receivables.build_facts(record, match, self.ledger, self.config["tolerance"])
        match = replace(match, invoice_id=facts["invoice"]["id"],
                        invoice_note=inv["note"] if facts["invoice"]["found"] else "")
        action = self.engine.evaluate("action", facts)
        step = self._emit(run_id, step, "rule", "decide_action", chosen=action.value, reason=action.reason,
                          extra={"rule": action.rule, "also_matched": [h.rule for h in action.hits[1:]]})
        reminder = self.engine.evaluate("reminder", facts)
        step = self._emit(run_id, step, "rule", "decide_reminder", chosen=reminder.value, reason=reminder.reason,
                          extra={"rule": reminder.rule})
        decision = Decision(action.value, action.rule, action.reason, action.hits,
                            ReminderDecision(reminder.value, reminder.rule, reminder.reason),
                            tuple(basis), _plain_facts(facts))

        template = pick_template(action.value, facts, reminder.value)
        template, text = self.replier.compose(template, info.language, facts)
        out = self.replier.send(item.id, match.party_id, info.language if info.language != "unknown" else "en",
                                template, text, action.value, match.status)
        if action.value == "record_promise":
            promise_id = f"promise:{item.id}"
            if not any(p["id"] == promise_id for p in self.ledger.promises):
                self.ledger.promises.append({"id": promise_id, "party_id": match.party_id,
                    "invoice_id": match.invoice_id, "amount_paise": record.amount_paise,
                    "due_date": record.promise_due, "status": "open"})
        layers = {l.name: ("ran" if l.ran else "skipped") for l in out.guard.layers}
        step = self._emit(run_id, step, "guard", "check_outgoing", chosen=out.guard.verdict,
                          reason="; ".join(f"{l.name}: {l.verdict}" + (f" {list(l.flags)}" if l.flags else "")
                                           for l in out.guard.layers), extra={"layers": layers})
        if out.requires_approval:
            step = self._emit(run_id, step, "human", "await_approval", chosen=out.status,
                              reason=f"waiting for approval ticket {out.approval_id}")

        trace = tuple({k: v for k, v in json_value(e).items() if k in _TRACE_KEYS}
                      for e in self.sink.events(run_id)[-step:])
        backends = {"sie": _backend_name(self.sie), "match_profile": self.profile, "match_scorers": scorers,
                    "extract_sie_layer": "ran" if self.extractor.use_sie else "skipped",
                    "guard_model_layer": layers.get("sie_guard_model", "skipped"),
                    "reply_draft": self.replier.last_draft,
                    "llm": getattr(self.llm, "model", None) if self.llm is not None else "none"}
        return T1Output(SCHEMA_VERSION, item.id, self.config["domain"], item, info, record, match, decision,
                        out, trace, backends)


def _cand(c):
    return Candidate(c.party_id, c.score)


def _plain_facts(facts: Mapping[str, Any]) -> dict:
    """Facts shown in the output: the values the rules saw, minus bulky strings."""
    keep = {"record": ("intent", "confidence", "amount_paise", "promise_due", "bereavement_cue"),
            "match": ("status", "confidence"), "party": ("id", "context", "reminders_sent"),
            "invoice": ("id", "outstanding_paise", "diff_paise", "tolerance_paise", "within_tolerance", "overdue_days"),
            "outstanding": ("total_paise", "after_paise"), "promise": ("due_date", "days_until_due")}
    out: dict[str, Any] = {k: {f: facts[k][f] for f in fields} for k, fields in keep.items()}
    out["today"] = facts["today"]
    return out


MEDIA_DIR = Path(__file__).resolve().parents[1] / "tests" / "t1" / "media"


@dataclass(frozen=True)
class DemoCase:
    item: InputItem
    expect: dict
    beats: tuple[str, ...] = ()          # which of the showcase moments this case stands for


def load_demo_cases(directory: Path = DEMO_DIR, live: bool = False) -> list[DemoCase]:
    """The demo cases. In a live run a voice / photo / PDF case reads its own file (`live_media_ref`, relative to
    the media directory) instead of the pre-processed stand-in named by `media_ref`."""
    cases = []
    for path in sorted(directory.glob("case_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        expect = data.pop("expect", {})
        beats = tuple(data.pop("beats", ()))
        live_ref = data.pop("live_media_ref", None)
        if live and data["form"] != "text":
            if not live_ref:
                raise ValueError(f"{path.stem}: a live run needs live_media_ref for a {data['form']} case")
            data["media_ref"] = live_ref
        cases.append(DemoCase(InputItem(**data), expect, beats))
    return cases


def load_demo_items(directory: Path = DEMO_DIR, live: bool = False) -> list[tuple[InputItem, dict]]:
    return [(c.item, c.expect) for c in load_demo_cases(directory, live)]


def build_demo_pipeline(seed: int = 7, sie: SIE | None = None, llm: Any = None, *, live: bool = False,
                        transcriber: Any = None, profile: str | None = None, llm_from_env: bool = True) -> Pipeline:
    from worlds.india_trade import build_world
    observation = build_world(seed).agent().observe()     # the agent's public view only
    overlay = json.loads((DEMO_DIR / "ledger_overlay.json").read_text(encoding="utf-8"))
    # Customers carry a few master-list aliases, as a real ledger would.
    for pid, aliases in overlay.get("aliases", {}).items():
        observation["parties"][pid]["aliases"] = aliases
    # A live run has no pre-processed store, so intake falls through to the transcriber.
    store = PreprocessedStore() if live else PreprocessedStore(DEMO_DIR / "preprocessed")
    return Pipeline(observation, overlay, sie=sie if sie is not None else sie_from_env(),
                    llm=llm if llm is not None or not llm_from_env else llm_module.from_env(), store=store,
                    transcriber=transcriber, profile=profile)


def run_demo(seed: int = 7, case: str | None = None, sie: SIE | None = None, llm: Any = None) -> list[dict]:
    pipe = build_demo_pipeline(seed, sie, llm)
    results = []
    for item, _ in load_demo_items():
        if case and item.id != case:
            continue
        data = pipe.process(item).to_json()
        validate_output(data)
        results.append(data)
    return results


def write_outputs(out: Path, results: Sequence[dict], summary: Mapping[str, Any]) -> None:
    """<case>.json for every result plus run_summary.json (the one file a screen needs)."""
    out.mkdir(parents=True, exist_ok=True)
    for r in results:
        (out / f"{r['case_id']}.json").write_text(
            json.dumps(r, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "run_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")     # key order is meant to be read


def _summary(results: Sequence[dict]) -> str:
    rows = ["id | form/lang | match | action | reminder | guard | outbound",
            "-- | --------- | ----- | ------ | -------- | ----- | --------"]
    for r in results:
        rows.append(" | ".join([r["case_id"], f"{r['input']['form']}/{r['intake']['language']}",
                                f"{r['match']['status']}:{r['match']['party_id']}", r["decision"]["action"],
                                r["decision"]["reminder"]["action"], r["outbound"]["guard"]["verdict"],
                                r["outbound"]["status"]]))
    return "\n".join(rows)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m t1.pipeline", description=__doc__.split("\n")[0])
    ap.add_argument("--demo", action="store_true", help="run the demo cases on the synthetic india_trade world")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--case", help="run one case id")
    ap.add_argument("--out", help="directory to write <case>.json files (nothing is written without this)")
    ap.add_argument("--summary", action="store_true", help="print a table instead of full JSON")
    ap.add_argument("--live", action="store_true",
                    help="use the real SIE (SIE_BASE_URL or SIE_API_KEY) and the real LLM (T1_LLM_*); voice / photo / "
                         "PDF cases are transcribed from the files in --media-dir")
    ap.add_argument("--media-dir", default=str(MEDIA_DIR), help="live: directory of the demo media files")
    ap.add_argument("--no-llm", action="store_true", help="live: run without the large LLM")
    ap.add_argument("--match-profile", help="matching profile (default: T1_MATCH_PROFILE, the config, then automatic)")
    args = ap.parse_args(argv)
    if not args.demo:
        ap.error("only --demo is supported from the command line")
    if args.live:
        from .live import run_live_cli
        return run_live_cli(args)
    from .live import build_summary
    cases = [c for c in load_demo_cases() if not args.case or c.item.id == args.case]
    pipe = build_demo_pipeline(args.seed, profile=args.match_profile)
    results = []
    for c in cases:
        data = pipe.process(c.item).to_json()
        validate_output(data)
        results.append(data)
    if not results:
        print("no case matched", file=sys.stderr)
        return 1
    if args.out:
        write_outputs(Path(args.out), results, build_summary("demo", cases, results, pipe, seed=args.seed))
    print(_summary(results) if args.summary else
          json.dumps(results, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
