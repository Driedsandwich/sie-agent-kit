import json
from pathlib import Path

from t1.calibrate import FIXTURES, calibrate_match, load_jsonl
from t1.match import (LexicalScorer, MatchConfig, Matcher, Party, PartyIndex, SieEmbedScorer, SieRerankScorer,
                      romanise, tokenize)
from worlds.india_trade import build_world
from t1_fakes import OverlapSIE


def parties():
    obs = build_world(7).agent().observe()
    return [Party(k, v["name"]) for k, v in sorted(obs["parties"].items()) if v["role"] == "customer"]


def matcher(**kw):
    return Matcher(PartyIndex(parties()), [(LexicalScorer(), 1.0)], MatchConfig(**kw))


def test_romanise_devanagari_names():
    assert romanise("ज़ेड ट्रेडर्स") == "zed tredars"
    assert tokenize("काइट ट्रेडर्स") == ["kait", "tredars"]


def test_fuzzy_names_match_the_right_party():
    m = matcher()
    for query, pid in [("SYNTH ZED COPR SUPLY", "C01"), ("Tamrind Shop", "C04"), ("मैंगो डिपो", "C08"),
                       ("SYNTHETIC ZED KITE TRADERS", "C03")]:
        r = m.match(query)
        assert (r.status, r.party_id) == ("matched", pid), query
        assert 0 < r.confidence <= 1 and r.margin >= 0.1


def test_generic_words_do_not_make_a_match():
    r = matcher().match("Synthetic Zed")
    assert (r.status, r.party_id) == ("no_match", None) and "no match" in r.reason


def test_unknown_names_are_not_guessed():
    m = matcher()
    for query in ["Rainbow Textiles", "Orchid Hardware Mart", "Copper Kettle Works"]:
        assert m.match(query).status != "matched", query
    assert m.match(None).status == "no_match"


def test_ambiguous_band_asks_instead_of_guessing():
    r = matcher().match("ज़ेड ट्रेडर्स")
    assert r.status == "ambiguous" and r.party_id is None and "not guessing" in r.reason


def test_sie_scorers_only_run_with_positive_weight():
    sie = OverlapSIE()
    idx = PartyIndex(parties())
    off = Matcher(idx, [(LexicalScorer(), 1.0), (SieEmbedScorer(sie, "e"), 0.0), (SieRerankScorer(sie, "r"), 0.0)])
    off.match("Mango Depot")
    assert sie.calls == [] and off.ran() == ["lexical"]
    on = Matcher(idx, [(LexicalScorer(), 0.5), (SieEmbedScorer(sie, "e"), 0.2), (SieRerankScorer(sie, "r"), 0.3)])
    r = on.match("Mango Depot")
    assert sorted(set(sie.calls)) == ["encode", "score"] and r.candidates[0].party_id == "C08"
    assert set(r.candidates[0].parts) == {"lexical", "sie_embed", "sie_rerank"}


def test_fixture_is_author_labelled_and_balanced():
    rows = load_jsonl(FIXTURES / "match_pairs.jsonl")
    assert len(rows) >= 24 and any(r["party_id"] is None for r in rows[:len(rows) // 2])
    assert any(r["party_id"] is None for r in rows[len(rows) // 2:])


def test_calibration_picks_on_first_half_and_measures_on_second():
    rows = load_jsonl(FIXTURES / "match_pairs.jsonl")
    report = calibrate_match(parties(), rows, [(LexicalScorer(), 1.0)])
    assert report["dev"]["n"] + report["test"]["n"] == len(rows)
    assert report["dev"]["false_accept"] == 0                  # by construction: the threshold was chosen on it
    # Second half: the four rows added after tuning include "Zed Traders" (labelled as no known party), which
    # the lexical scorer still accepts as Kite Traders. That one false accept is real and is kept visible.
    assert report["test"]["false_accept"] == 1
    assert report["test"]["accepted_correct"] >= 8 and report["backend"] == "stub"
    assert 0.55 < report["chosen_accept"] < 0.8
