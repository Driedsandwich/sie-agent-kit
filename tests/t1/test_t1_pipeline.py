import json
import re
from pathlib import Path

import pytest

from agentkit.surface.validation import ValidationError
from t1 import pipeline
from t1.intake import PreprocessedStore
from t1.pipeline import Pipeline, build_demo_pipeline, load_demo_items, run_demo
from t1.schema import InputItem, validate_output
from worlds.india_trade import build_world
from t1_fakes import KeywordGuardSIE

PKG = Path(pipeline.__file__).parent


def test_five_demo_cases_do_what_their_expectations_say():
    pipe = build_demo_pipeline()
    cases = load_demo_items()
    assert len(cases) == 5
    forms, languages = set(), set()
    for item, expect in cases:
        out = pipe.process(item).to_json()
        validate_output(out)
        forms.add(out["input"]["form"]); languages.add(out["intake"]["language"])
        assert out["match"]["status"] == expect["match_status"], item.id
        assert out["match"]["party_id"] == expect["party_id"], item.id
        assert out["decision"]["action"] == expect["action"], item.id
        assert out["decision"]["reminder"]["action"] == expect["reminder"], item.id
        assert out["outbound"]["language"] == expect["language"] == out["intake"]["language"], item.id
        assert out["outbound"]["status"] == expect["outbound_status"], item.id
        if "rule" in expect:
            assert out["decision"]["rule"] == expect["rule"]
        assert out["decision"]["reason"] and out["trace"]
    assert forms == {"text", "voice", "photo", "pdf"} and languages == {"en", "hi-Latn", "hi-Deva"}


def test_demo_is_the_requested_mix():
    by_id = {r["case_id"]: r for r in run_demo()}
    assert by_id["case_01_text_en"]["match"]["status"] == "matched"            # fuzzy name resolved
    assert by_id["case_01_text_en"]["record"]["payer_name"] == "SYNTH ZED COPR SUPLY"
    assert by_id["case_03_photo_hindi"]["decision"]["action"] == "ask_clarification"   # asks, does not guess
    assert by_id["case_03_photo_hindi"]["match"]["party_id"] is None
    stop = by_id["case_04_pdf_overpayment"]
    assert stop["decision"]["rule"] == "payment_outside_tolerance" and stop["outbound"]["status"] == "pending_approval"
    assert by_id["case_05_text_hinglish_bereavement"]["decision"]["reminder"]["rule"] == "no_reminder_bereavement"
    assert by_id["case_02_voice_hinglish"]["decision"]["reminder"]["rule"] == "no_reminder_before_promise_due"
    voice = by_id["case_02_voice_hinglish"]["intake"]
    assert voice["method"] == "preprocessed" and voice["model"] and voice["processed_at"]


def test_two_runs_are_byte_identical_and_carry_no_timing():
    a = json.dumps(run_demo(), sort_keys=True, ensure_ascii=False)
    b = json.dumps(run_demo(), sort_keys=True, ensure_ascii=False)
    assert a == b
    assert "latency" not in a and "cost_usd" not in a


def test_backends_are_stated_per_layer():
    out = run_demo()[0]["backends"]
    assert out == {"sie": "stub", "match_profile": "offline", "match_scorers": ["lexical"], "extract_sie_layer": "skipped",
                   "guard_model_layer": "skipped", "reply_draft": "template", "llm": "none"}
    trace = run_demo()[0]["trace"]
    assert any(e["task"] == "extract_sie_layer" and e["chosen"] == "skipped" for e in trace)


def test_two_reminders_already_sent_hands_off_to_a_person():
    pipe = build_demo_pipeline()
    item = InputItem("x1", "text", "customer_chat", "hi-Latn",
                     text="Namaste, main Lotus Stores se baat kar raha hu. Bas ek sawaal hai.")
    out = pipe.process(item).to_json()
    assert out["match"]["party_id"] == "C06"
    assert out["decision"]["reminder"]["action"] == "handoff_to_human"
    assert out["decision"]["action"] == "ask_clarification"        # extraction too thin to act on
    assert {b["source"] for b in out["decision"]["history_basis"]} >= {"reminder_history", "promise_ledger"}


def test_discount_request_goes_to_the_owner():
    pipe = build_demo_pipeline()
    item = InputItem("x2", "text", "customer_chat", "hi-Latn",
                     text="Namaste, main Tamarind Shop se bol raha hu. Rs 200 ki chhoot de do toh kal tak dunga.")
    out = pipe.process(item).to_json()
    assert out["decision"]["rule"] == "discount_needs_owner" and out["decision"]["action"] == "hold_for_human"
    assert out["outbound"]["status"] == "ready_to_send"          # the reply promises nothing


def test_guard_model_layer_runs_when_backend_is_not_the_stub():
    obs = build_world(7).agent().observe()
    pipe = Pipeline(obs, sie=KeywordGuardSIE(), profile="offline")
    pipe.guard.enable_model = True
    pipe.guard.sie = KeywordGuardSIE()
    out = pipe.process(InputItem("x3", "text", "chat", "en", text="UPI/CR/504812277701/ZED KITE TRADERS/Rs 1,180/-")).to_json()
    assert out["outbound"]["guard"]["layers"][1]["ran"] is True


def test_missing_media_without_preprocessed_text_is_a_clear_error():
    from t1.intake import IntakeUnavailable
    pipe = Pipeline(build_world(7).agent().observe(), store=PreprocessedStore())
    with pytest.raises(IntakeUnavailable):
        pipe.process(InputItem("z", "voice", "voice_note", media_ref="a.ogg"))


def test_cli_writes_files_only_when_asked(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert pipeline.main(["--demo", "--summary"]) == 0
    assert list(tmp_path.iterdir()) == []
    assert "case_04_pdf_overpayment" in capsys.readouterr().out
    out = tmp_path / "out"
    assert pipeline.main(["--demo", "--out", str(out), "--case", "case_01_text_en"]) == 0
    files = sorted(out.iterdir())
    assert [f.name for f in files] == ["case_01_text_en.json", "run_summary.json"]
    validate_output(json.loads(files[0].read_text(encoding="utf-8")))
    assert json.loads(files[1].read_text(encoding="utf-8"))["mode"] == "demo"
    assert pipeline.main(["--demo", "--case", "nope"]) == 1


def test_agent_boundary_and_hygiene():
    sources = {p: p.read_text(encoding="utf-8") for p in list(PKG.rglob("*.py")) + list(PKG.rglob("*.json")) + list(PKG.rglob("*.md"))
               + list(Path(__file__).parent.rglob("*.py")) + list(Path(__file__).parent.rglob("*.jsonl"))}
    banned = ["ground" + "_truth", "grader" + "_state", "/Us" + "ers/", "/pri" + "vate/", "kishi" + "moto"]
    for path, text in sources.items():
        if path.name == "test_t1_pipeline.py":
            continue
        for word in banned:
            assert word not in text, f"{word!r} in {path.name}"
    assert any("worlds" in t for t in sources.values())            # control: the scan does read files
    secrets = re.compile(r"sk-[A-Za-z0-9]{20,}")
    assert not any(secrets.search(t) for t in sources.values())


@pytest.mark.parametrize("text", [
    "Namaste, main Lotus Stores se baat kar raha hu. Bas ek sawaal hai.",          # thin extraction
    "Kal tak 1,180 rupaye bhej dunga.",                                              # promise without a name
    "Namaste, main Kite Traders se bol raha hu. 1,180 rupaye bhej dunga.",           # promise without a date
    "I will pay INR 1180.00 by tomorrow.",
    "Rs 500 ki chhoot de do",
])
def test_outgoing_text_never_has_an_empty_or_placeholder_value(text):
    out = build_demo_pipeline().process(InputItem("y", "text", "customer_chat", text=text)).to_json()
    body = out["outbound"]["text"]
    assert body.strip() and "Rs ?" not in body and "{" not in body and " - " not in body
    assert out["outbound"]["template"] != "promise_noted" or "2025" in body



def test_offline_demo_resources_are_in_package_data():
    import tomllib

    root = PKG.parent
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    data = config["tool"]["setuptools"].get("package-data", {})
    included = {path for package, patterns in data.items() for pattern in patterns
                for path in root.joinpath(*package.split(".")).glob(pattern)}
    assets = root / "worlds" / "india_trade" / "assets"
    required = {assets / "NotoSansDevanagari.ttf", assets / "OFL.txt",
                PKG / "domains" / "receivables.json", *pipeline.DEMO_DIR.rglob("*.json")}
    assert required <= included


def test_retry_returns_only_this_attempts_trace():
    pipe = build_demo_pipeline()
    item, _ = load_demo_items()[3]
    first = pipe.process(item)
    second = pipe.process(item)
    assert second.outbound.approval_id == first.outbound.approval_id
    assert second.trace == first.trace
    assert len(pipe.sink.events()) == 2 * len(first.trace)


@pytest.mark.parametrize("source", ["text", "llm"])
def test_impossible_promise_date_asks_for_details(source):
    from t1.llm import ScriptedLLM

    text = "From Lantern Supply, I will pay Rs 1180"
    llm = None
    if source == "text":
        text += " by 2025-02-29"
    else:
        llm = ScriptedLLM([("Extract trade", '{"promise_due":"2025-02-29"}')], default="")
    out = build_demo_pipeline(llm=llm).process(InputItem("bad-date", "text", "chat", "en", text=text))
    assert out.record.promise_due is None
    assert out.decision.rule == "promise_incomplete"
    assert out.outbound.template == "ask_details"


def test_recorded_promise_survives_the_next_message_without_duplicate_rows():
    from datetime import timedelta

    pipe = build_demo_pipeline()
    promise = InputItem("promise", "text", "chat", text="From Zed Kite Traders, I will pay Rs 1180 tomorrow.")
    for _ in range(2):
        assert pipe.process(promise).decision.action == "record_promise"
    followup = pipe.process(InputItem("follow", "text", "chat", text="From Zed Kite Traders, hello."))
    assert followup.decision.reminder.action == "no_reminder"
    saved, = pipe.ledger.open_promises("C03")
    assert (saved["due_date"], saved["amount_paise"]) == ("2025-02-13", 118000)
    assert any(b["source"] == "promise_ledger" and b["id"] == saved["id"]
               for b in followup.decision.history_basis)
    pipe.ledger.today += timedelta(days=2)
    later = pipe.process(InputItem("later", "text", "chat", text="From Zed Kite Traders, hello."))
    assert later.decision.reminder.action == "send_reminder"


def test_overdue_history_does_not_hide_a_current_promise():
    pipe = build_demo_pipeline()
    out = pipe.process(InputItem("new", "text", "chat",
        text="From Zed Lotus Stores, I will pay Rs 1180 tomorrow."))
    assert out.decision.action == "record_promise"
    followup = pipe.process(InputItem("again", "text", "chat", text="From Zed Lotus Stores, hello."))
    assert followup.decision.reminder.action == "no_reminder"
    assert "2025-02-13" in followup.decision.reminder.reason
