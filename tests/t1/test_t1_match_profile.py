"""The `sie_rerank` match profile: lexical plus the SIE reranker, no embedding model."""
import json

import pytest

from t1 import calibrate
from t1.calibrate import calibrate_match, load_jsonl
from t1.domains import receivables
from t1.match import Party
from t1.pipeline import Pipeline, build_demo_pipeline, build_scorers, load_demo_items, match_config, resolve_profile
from t1.schema import validate_output
from worlds.india_trade import build_world

from t1_fakes import RealLookingSIE

FIXTURES = calibrate.FIXTURES
GTE = "Alibaba-NLP/gte-reranker-modernbert-base"


def parties():
    obs = build_world(7).agent().observe()
    return [Party(k, v["name"]) for k, v in sorted(obs["parties"].items()) if v["role"] == "customer"]


def test_profile_choice_order_and_unknown_names(monkeypatch):
    cfg = receivables.load_config()
    assert resolve_profile(cfg, False) == "offline" and resolve_profile(cfg, True) == "sie"
    cfg["matching"]["profile"] = "offline"
    assert resolve_profile(cfg, True) == "offline"                       # the config field beats the automatic choice
    monkeypatch.setenv("T1_MATCH_PROFILE", "sie_rerank")
    assert resolve_profile(cfg, True) == "sie_rerank"                    # the environment beats the config
    assert resolve_profile(cfg, True, "sie") == "sie"                    # an explicit argument beats the environment
    monkeypatch.setenv("T1_MATCH_PROFILE", "nope")
    with pytest.raises(ValueError, match="unknown match profile"):
        resolve_profile(cfg, True)


def test_rerank_profile_names_the_gte_model_and_uses_no_embedding():
    cfg = receivables.load_config()
    sie = RealLookingSIE()
    scorers = build_scorers(cfg, sie, "sie_rerank")
    assert [(s.name, w) for s, w in scorers] == [("lexical", 0.6), ("sie_rerank", 0.4)]
    assert scorers[1][0].model == GTE
    assert build_scorers(cfg, sie, "sie")[2][0].model == cfg["matching"]["models"]["rerank"]   # the old profile is untouched


def test_profile_own_threshold_is_used_only_for_that_profile():
    cfg = receivables.load_config()
    assert match_config(cfg, "sie_rerank").accept == cfg["matching"]["profiles"]["sie_rerank"]["accept"]
    del cfg["matching"]["profiles"]["sie_rerank"]["accept"]          # without its own value it falls back to the shared one
    assert match_config(cfg, "sie_rerank").accept == cfg["matching"]["accept"]
    cfg["matching"]["profiles"]["sie_rerank"]["accept"] = 0.71
    assert match_config(cfg, "sie_rerank").accept == 0.71 and match_config(cfg, "sie").accept == cfg["matching"]["accept"]


def test_pipeline_runs_on_a_real_looking_server_with_the_rerank_profile(monkeypatch):
    monkeypatch.setenv("T1_MATCH_PROFILE", "sie_rerank")
    sie = RealLookingSIE()
    pipe = build_demo_pipeline(sie=sie)
    seen = set()
    for item, _ in load_demo_items():
        out = pipe.process(item).to_json()
        validate_output(out)
        seen.add(tuple(out["backends"]["match_scorers"]))
        assert out["backends"]["match_profile"] == "sie_rerank" and out["backends"]["sie"] == "sie"
        assert out["backends"]["extract_sie_layer"] == "ran" and out["backends"]["guard_model_layer"] == "ran"
    assert seen == {("lexical", "sie_rerank")}
    ops = {c for c in sie.calls}
    assert ("score", GTE) in ops and not any(op == "encode" for op, _ in sie.calls)
    assert any(op == "classify" for op, _ in sie.calls)       # the guard model layer asked the server
    # (SIE span extraction runs only when the fixed-form readers are incomplete, so no "extract" call is required.)


def test_calibrate_match_fits_a_threshold_for_the_rerank_profile():
    cfg = receivables.load_config()
    sie = RealLookingSIE(scale=4.0)                                      # raw scores outside 0..1 on purpose
    scorers = build_scorers(cfg, sie, "sie_rerank")
    rows = load_jsonl(FIXTURES / "match_pairs.jsonl")
    report = calibrate_match(parties(), rows, scorers, match_config(cfg, "sie_rerank"), sie)
    assert report["scorers"] == ["lexical", "sie_rerank"] and report["backend"] == "sie"
    assert report["dev"]["false_accept"] == 0 and report["dev"]["n"] + report["test"]["n"] == len(rows)
    raw = report["rerank_raw_range"]
    assert raw["model"] == GTE and raw["raw_max"] > 1.0 and raw["inside_calibration"] is False
    assert 0 < report["chosen_accept"] <= 1.01


def test_calibrate_match_cli_selects_the_profile_and_prints_where_the_value_goes(monkeypatch, tmp_path):
    sie = RealLookingSIE()
    monkeypatch.setattr(calibrate, "sie_from_env", lambda: sie)
    out = tmp_path / "match.json"
    assert calibrate.main(["match", "--profile", "sie_rerank", "--out", str(out)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["profile"] == "sie_rerank" and report["scorers"] == ["lexical", "sie_rerank"]
    assert "matching.profiles.sie_rerank.accept" in report["config_hint"]
    monkeypatch.setenv("T1_MATCH_PROFILE", "sie_rerank")                 # the environment variable reaches calibrate too
    assert calibrate.main(["match", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["profile"] == "sie_rerank"
