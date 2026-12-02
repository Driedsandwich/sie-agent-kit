"""One pipe: intake -> extract -> match -> decide (rules) -> reply (guard + approval gate).

    python -m t1.pipeline --demo [--out DIR] [--summary] [--case ID] [--seed 7]

Only `world.agent().observe()` is read from the synthetic world. Output JSON contains no wall-clock
time and no measured latency, so two runs with the same seed print identical JSON.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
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


def build_scorers(config: Mapping[str, Any], sie: SIE, profile: str) -> list:
    """Scorers and weights for a profile; shared with t1.calibrate so thresholds are fitted on what runs."""
    m = config["matching"]
    weights = m["profiles"][profile]
    scorers = [(LexicalScorer(), weights.get("lexical", 0.0))]
    if weights.get("sie_embed", 0.0) > 0:
        scorers.append((SieEmbedScorer(sie, m["models"]["embed"]), weights["sie_embed"]))
    if weights.get("sie_rerank", 0.0) > 0:
        cal = m["rerank_calibration"]
        scorers.append((SieRerankScorer(sie, m["models"]["rerank"], cal["lo"], cal["hi"]), weights["sie_rerank"]))
    return scorers


class Pipeline:
    def __init__(self, observation: Mapping[str, Any], overlay: Mapping[str, Any] | None = None, *,
                 sie: SIE | None = None, llm: Any = None, store: PreprocessedStore | None = None,
                 transcriber: Any = None, config: Mapping[str, Any] | None = None, profile: str | None = None):
        self.config = dict(config or receivables.load_config())
        self.sie = sie if sie is not None else StubSIE()
        self.llm = llm
        self.sie_is_real = not isinstance(self.sie, StubSIE)
        self.profile = profile or ("sie" if self.sie_is_real else "offline")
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
        m = self.config["matching"]
        return Matcher(PartyIndex(self.ledger.party_index_parties()),
                       build_scorers(self.config, self.sie, self.profile), MatchConfig(m["accept"], m["floor"], m["min_margin"]))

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
                                template, text)
        layers = {l.name: ("ran" if l.ran else "skipped") for l in out.guard.layers}
        step = self._emit(run_id, step, "guard", "check_outgoing", chosen=out.guard.verdict,
                          reason="; ".join(f"{l.name}: {l.verdict}" + (f" {list(l.flags)}" if l.flags else "")
                                           for l in out.guard.layers), extra={"layers": layers})
        if out.requires_approval:
            step = self._emit(run_id, step, "human", "await_approval", chosen=out.status,
                              reason=f"waiting for approval ticket {out.approval_id}")

        trace = tuple({k: v for k, v in json_value(e).items() if k in _TRACE_KEYS}
                      for e in self.sink.events(run_id))
        backends = {"sie": _backend_name(self.sie), "match_scorers": scorers,
                    "extract_sie_layer": "ran" if self.extractor.use_sie else "skipped",
                    "guard_model_layer": layers.get("sie_guard_model", "skipped"),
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


def load_demo_items(directory: Path = DEMO_DIR) -> list[tuple[InputItem, dict]]:
    items = []
    for path in sorted(directory.glob("case_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        expect = data.pop("expect", {})
        items.append((InputItem(**data), expect))
    return items


def build_demo_pipeline(seed: int = 7, sie: SIE | None = None, llm: Any = None) -> Pipeline:
    from worlds.india_trade import build_world
    observation = build_world(seed).agent().observe()     # the agent's public view only
    overlay = json.loads((DEMO_DIR / "ledger_overlay.json").read_text(encoding="utf-8"))
    # Customers carry a few master-list aliases, as a real ledger would.
    for pid, aliases in overlay.get("aliases", {}).items():
        observation["parties"][pid]["aliases"] = aliases
    store = PreprocessedStore(DEMO_DIR / "preprocessed")
    return Pipeline(observation, overlay, sie=sie if sie is not None else sie_from_env(),
                    llm=llm if llm is not None else llm_module.from_env(), store=store)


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
    args = ap.parse_args(argv)
    if not args.demo:
        ap.error("only --demo is supported from the command line")
    results = run_demo(args.seed, args.case)
    if not results:
        print("no case matched", file=sys.stderr)
        return 1
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        for r in results:
            (out / f"{r['case_id']}.json").write_text(
                json.dumps(r, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    print(_summary(results) if args.summary else
          json.dumps(results, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
