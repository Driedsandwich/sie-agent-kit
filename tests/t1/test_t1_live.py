"""`python -m t1.pipeline --demo --live` with every outside service replaced by an offline stand-in.

The SIE client is `RealLookingSIE` (not a StubSIE, so every SIE layer runs), the large LLM is scripted, and the
transcriber is the real `SIETranscriber` talking to a fake HTTP opener that answers from the media files' written
truth. Nothing here proves a real model reads the files; it proves the wiring, the summary and the guard.
"""
import base64
import io
import json
import urllib.error
from pathlib import Path

import pytest

from t1 import live, llm as llm_module, pipeline, transcribe
from t1.llm import ScriptedLLM
from t1.pipeline import load_demo_cases

from t1_fakes import RealLookingSIE

MEDIA = Path(__file__).parent / "media"
HOST = "http://marker-host.test:9999"
KEY = "sk-live-MARKER-0123456789abcdef"
LLM_KEY = "sk-llm-MARKER-0123456789abcdef"


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _truth():
    return {r["file"]: r for r in json.loads((MEDIA / "expected.json").read_text(encoding="utf-8"))["items"]}


class MediaOpener:
    """Answers an extract request with the written truth of the file it carries; `fail` makes one form fail."""

    def __init__(self, fail=None):
        self.requests, self.fail, self.truth = [], fail, _truth()

    def open(self, req, timeout=None):
        self.requests.append(req)
        item = json.loads(req.data)["items"][0]
        kind = "audio" if "audio" in item else "images"
        if self.fail == kind:
            raise urllib.error.HTTPError(req.full_url, 500, "boom " + KEY, {}, io.BytesIO(b""))
        blob = base64.b64decode(item["audio"]["data"] if kind == "audio" else item["images"][0]["data"])
        row = next(r for f, r in self.truth.items() if (MEDIA / f).read_bytes() == blob)
        if kind == "audio":
            body = {"model": "m", "items": [{"id": "i", "entities": [], "data": {"text": row["text"]}}]}
        else:
            body = {"model": "m", "items": [{"id": "i", "entities": [{"text": row["text"], "label": "markdown", "score": 1}]}]}
        return Resp(json.dumps(body).encode())


def passthrough_llm(bad_rewrite=None):
    """Rewrites a reply to itself (or to `bad_rewrite[language]`); extraction requests get the empty answer."""
    def script(messages):
        if not messages[0]["content"].startswith("Rewrite the message"):
            return "{}"
        text = messages[1]["content"]
        return (bad_rewrite or {}).get(llm_module and _lang(text), text)
    return ScriptedLLM(script, model="fake-big-llm")


def _lang(text):
    from t1.intake import detect_language
    return detect_language(text)


@pytest.fixture
def live_env(monkeypatch):
    """Environment and patches for `pipeline.main([... --live ...])`. Returns the objects to inspect."""
    monkeypatch.setenv("SIE_BASE_URL", HOST)
    monkeypatch.setenv("SIE_API_KEY", KEY)
    monkeypatch.setenv("T1_LLM_BASE_URL", HOST + "/v1")
    monkeypatch.setenv("T1_LLM_API_KEY", LLM_KEY)
    monkeypatch.setenv("T1_LLM_MODEL", "fake-big-llm")
    monkeypatch.setenv("T1_MATCH_PROFILE", "sie_rerank")
    env = type("Env", (), {})()
    env.sie, env.llm, env.opener = RealLookingSIE(rerank="lexical"), passthrough_llm(), MediaOpener()
    monkeypatch.setattr(pipeline, "sie_from_env", lambda: env.sie)
    monkeypatch.setattr(llm_module, "from_env", lambda: env.llm)
    monkeypatch.setattr(transcribe.request, "build_opener", lambda *a, **k: env.opener)
    return env


def run_main(tmp_path, *extra):
    out = tmp_path / "out"
    code = pipeline.main(["--demo", "--live", "--out", str(out), "--summary", *extra])
    return code, out


def summary_of(out):
    return json.loads((out / "run_summary.json").read_text(encoding="utf-8"))


def test_live_run_writes_five_cases_and_one_summary(live_env, tmp_path):
    code, out = run_main(tmp_path)
    assert code == 0
    assert sorted(p.name for p in out.iterdir()) == sorted(
        [f"{c.item.id}.json" for c in load_demo_cases()] + ["run_summary.json"])
    s = summary_of(out)
    t = s["totals"]
    assert (t["cases"], t["errors"], t["met_expectation"]) == (5, 0, 5)
    assert t["forms"] == ["pdf", "photo", "text", "voice"] and t["languages"] == ["en", "hi-Deva", "hi-Latn"]
    assert s["backends"] == {
        "sie": "sie", "llm": "fake-big-llm", "match_profile": "sie_rerank", "match_scorers": ["lexical", "sie_rerank"],
        "extraction_model": "urchade/gliner_multi-v2.1", "guard_model": "knowledgator/gliclass-multilang-mini",
        "voice_model": "openai/whisper-large-v3-turbo", "image_model": "lightonai/LightOnOCR-2-1B:transformers"}
    assert {b["beat"]: b["holds"] for b in s["showcase"]} == {
        "messy_reference_matched": True, "asks_instead_of_guessing": True, "held_back_by_rule": True,
        "final_output_and_messages": True}
    assert len([b for b in s["showcase"] if b["beat"] == "held_back_by_rule"]) == 2      # cases 04 and 05
    assert t["waiting_for_a_person"] == 1                                                  # only the overpayment
    assert (t["llm_failed_calls"], t["sie_failed_calls"], t["replies_written_by_llm"]) == (0, 0, 5)
    assert t["sie_models_called"] == ["Alibaba-NLP/gte-reranker-modernbert-base", "knowledgator/gliclass-multilang-mini",
                                      "lightonai/LightOnOCR-2-1B:transformers", "openai/whisper-large-v3-turbo"]   # no text-layer entry


def test_each_case_row_says_what_ran_and_how_long(live_env, tmp_path):
    _, out = run_main(tmp_path)
    rows = {r["case_id"]: r for r in summary_of(out)["cases"]}
    voice, photo, pdf, text = (rows["case_02_voice_hinglish"], rows["case_03_photo_hindi"],
                               rows["case_04_pdf_overpayment"], rows["case_01_text_en"])
    assert voice["intake"]["method"] == "sie" and voice["intake"]["model"] == "openai/whisper-large-v3-turbo"
    assert voice["intake"]["model_called"] is True and voice["intake"]["ms"] is not None
    assert photo["intake"]["model"] == "lightonai/LightOnOCR-2-1B:transformers" and photo["language"] == "hi-Deva"
    assert pdf["intake"]["model"] == transcribe.TEXT_LAYER_MODEL and pdf["intake"]["model_called"] is False
    assert "no model call" in pdf["intake"]["source"]
    assert text["intake"]["method"] == "direct" and text["intake"]["model"] is None
    for r in (text, voice, photo, pdf):
        stages = {e["stage"] for e in r["sie"]["calls"]}
        assert {"match", "guard"} <= stages, r["case_id"]
        gte = r["sie"]["by_model"]["Alibaba-NLP/gte-reranker-modernbert-base"]
        assert gte["calls"] == 1 and gte["ms"] >= 0
        assert r["llm"]["model"] == "fake-big-llm" and r["llm"]["n_calls"] >= 1
        names = [l["name"] for l in r["guard"]["layers"]]
        assert names == ["fixed_checks", "sie_guard_model", "decision_consistency"]
        assert all(l["ran"] for l in r["guard"]["layers"])
        assert r["match"]["scorers"] == ["lexical", "sie_rerank"] and r["expectation"] == {"met": True, "mismatches": {}}
    for r in (voice, photo):                                  # the read text is checked against the written truth
        assert r["transcript_check"]["cer"] == 0.0 and r["transcript_check"]["amount_ok"] is True
    assert photo["transcript_check"]["reference_ok"] is True
    assert pdf["outbound"]["status"] == "pending_approval" and pdf["outbound"]["requires_approval"] is True
    assert pdf["outbound"]["approval_id"] and pdf["decision"]["rule"] == "payment_outside_tolerance"
    assert photo["decision"]["action"] == "ask_clarification" and photo["match"]["party_id"] is None


def test_case_json_stays_free_of_timings_and_media_is_read_through_the_transcriber(live_env, tmp_path):
    _, out = run_main(tmp_path)
    for name in ("case_02_voice_hinglish", "case_03_photo_hindi", "case_04_pdf_overpayment"):
        text = (out / f"{name}.json").read_text(encoding="utf-8")
        data = json.loads(text)
        assert data["intake"]["method"] == "sie" and "latency" not in text and '"ms"' not in text
        assert data["input"]["media_ref"] == next(c for c in load_demo_cases(live=True) if c.item.id == name).item.media_ref
        assert "/" not in data["input"]["media_ref"]
    assert len(live_env.opener.requests) == 2                 # voice and photo; the PDF text layer needs no server


def test_summary_and_cases_leak_no_address_key_or_path(live_env, tmp_path):
    _, out = run_main(tmp_path)
    blob = "\n".join(p.read_text(encoding="utf-8") for p in out.iterdir())
    for secret in (HOST, "marker-host", KEY, LLM_KEY, "/Us" + "ers/", "/pri" + "vate/", "/tmp/"):
        assert secret not in blob, secret
    assert "Alibaba-NLP/gte-reranker-modernbert-base" in blob and "whisper-large-v3-turbo" in blob   # control: the scan reads


def test_one_failing_case_is_recorded_and_the_rest_still_run(live_env, tmp_path):
    live_env.opener = MediaOpener(fail="audio")
    code, out = run_main(tmp_path)
    assert code == 2
    s = summary_of(out)
    rows = {r["case_id"]: r for r in s["cases"]}
    assert s["totals"]["errors"] == 1 and s["totals"]["cases"] == 5
    err = rows["case_02_voice_hinglish"]["error"]
    assert err["type"] == "SIEError" and KEY not in json.dumps(s) and "Authorization: [REDACTED]" in err["message"]
    assert all("error" not in r for k, r in rows.items() if k != "case_02_voice_hinglish")
    assert not (out / "case_02_voice_hinglish.json").exists() and (out / "case_03_photo_hindi.json").exists()
    assert {b["beat"]: b["holds"] for b in s["showcase"]}["final_output_and_messages"] is False


def test_a_confirming_llm_draft_for_the_unplaced_photo_waits_for_a_person(live_env, tmp_path):
    draft = "धन्यवाद। आपके Rs 1,180.00 मिल गए हैं और आपके खाते में जोड़ दिए गए हैं।"
    live_env.llm = passthrough_llm({"hi-Deva": draft})
    _, out = run_main(tmp_path)
    row = {r["case_id"]: r for r in summary_of(out)["cases"]}["case_03_photo_hindi"]
    assert row["outbound"]["text"] == draft
    layers = {l["name"]: l for l in row["guard"]["layers"]}
    assert layers["decision_consistency"]["flags"] == ["payment_confirmed_without_match"]
    assert layers["fixed_checks"]["verdict"] == "pass" and layers["sie_guard_model"]["verdict"] == "pass"
    assert row["guard"]["verdict"] == "needs_review" and row["outbound"]["status"] == "pending_review"
    assert row["outbound"]["requires_approval"] is True and row["expectation"]["met"] is False
    assert row["expectation"]["mismatches"] == {"outbound_status": {"expected": "ready_to_send", "got": "pending_review"}}


def test_a_failing_llm_shows_in_the_summary_and_the_replies_fall_back_to_the_templates(live_env, tmp_path, capsys):
    def boom(messages):
        raise llm_module.LLMError("LLM HTTP 500 (Authorization: [REDACTED])")
    live_env.llm = ScriptedLLM(boom, model="fake-big-llm")
    code, out = run_main(tmp_path)
    s = summary_of(out)
    t = s["totals"]
    assert code == 0 and (t["cases"], t["errors"]) == (5, 0)
    assert t["llm_calls"] >= 5 and t["llm_failed_calls"] == t["llm_calls"]
    assert (t["replies_written_by_llm"], t["replies_from_template"]) == (0, 5)
    for r in s["cases"]:
        assert r["outbound"]["draft"] == "template_llm_failed" and r["llm"]["n_failed"] == r["llm"]["n_calls"] >= 1
        assert all(c["ok"] is False and c["error"] == "LLMError" for c in r["llm"]["calls"])
        assert r["expectation"]["met"] is True                 # the template replies still give the expected outcome
    assert "LLM and 0 SIE calls failed" in capsys.readouterr().err


def test_a_rewrite_in_another_language_is_rejected_and_the_summary_says_so(live_env, tmp_path):
    live_env.llm = passthrough_llm({"hi-Deva": "Thank you, your payment is noted."})
    _, out = run_main(tmp_path)
    rows = {r["case_id"]: r for r in summary_of(out)["cases"]}
    assert rows["case_03_photo_hindi"]["outbound"]["draft"] == "template_llm_rejected"
    assert rows["case_01_text_en"]["outbound"]["draft"] == "llm"


def test_a_sie_failure_stops_that_case_only_and_names_the_failed_call(live_env, tmp_path):
    from agentkit.sie import SIEError

    class FlakyGuard(RealLookingSIE):
        def classify(self, text, labels, model):
            if "2025-02-13" in text:                       # the reply that records case 02's promise
                raise SIEError("SIE HTTP 500 (Authorization: [REDACTED])")
            return super().classify(text, labels, model)
    live_env.sie = FlakyGuard(rerank="lexical")
    _, out = run_main(tmp_path)
    s = summary_of(out)
    failed = [r for r in s["cases"] if "error" in r]
    assert 1 <= len(failed) < 5 and all(r["error"]["type"] == "SIEError" for r in failed)
    assert any(c["ok"] is False and c["error"] == "SIEError"
               for r in failed for c in r["calls_before_failure"]["sie"])
    assert s["totals"]["errors"] == len(failed)


def test_live_needs_a_real_sie_and_an_llm_or_the_no_llm_flag(live_env, tmp_path, capsys):
    from agentkit.sie import StubSIE
    live_env.llm = None
    assert pipeline.main(["--demo", "--live", "--summary"]) == 2
    assert "large LLM" in capsys.readouterr().err
    code, out = run_main(tmp_path, "--no-llm")
    assert code == 0 and summary_of(out)["backends"]["llm"] == "none"
    assert all(r["llm"]["n_calls"] == 0 for r in summary_of(out)["cases"])
    live_env.sie = StubSIE()
    assert pipeline.main(["--demo", "--live", "--summary"]) == 2
    assert "real SIE" in capsys.readouterr().err
    with pytest.raises(ValueError):
        live.run_live(sie=StubSIE(), llm=None, transcriber=None)


def test_every_live_media_ref_is_a_file_with_a_matching_truth_row():
    truth = {r["case_id"]: r for r in json.loads((MEDIA / "expected.json").read_text(encoding="utf-8"))["items"]
             if r.get("case_id")}
    media_cases = [c for c in load_demo_cases(live=True) if c.item.form != "text"]
    assert len(media_cases) == 3
    for c in media_cases:
        row = truth[c.item.id]
        assert row["file"] == c.item.media_ref and row["form"] == c.item.form and (MEDIA / row["file"]).is_file()
    assert [c.item.media_ref for c in load_demo_cases(live=False) if c.item.form != "text"] == [
        "voice_note_02.ogg", "payment_screenshot_03.png", "bank_statement_04.pdf"]      # the offline path is unchanged


def test_demo_summary_has_no_timings_and_is_reproducible(tmp_path):
    runs = []
    for name in ("a", "b"):
        out = tmp_path / name
        assert pipeline.main(["--demo", "--out", str(out), "--summary"]) == 0
        runs.append((out / "run_summary.json").read_text(encoding="utf-8"))
    assert runs[0] == runs[1]
    s = json.loads(runs[0])
    assert s["mode"] == "demo" and s["totals"]["sie_ms_total"] == 0 and s["totals"]["llm_calls"] == 0
    assert s["backends"]["sie"] == "stub" and s["totals"]["met_expectation"] == 5
    assert {b["beat"]: b["holds"] for b in s["showcase"]}["messy_reference_matched"] is True


def test_summary_does_not_claim_a_reviewed_reply_passed_the_rule_layers(live_env, tmp_path):
    live_env.llm = passthrough_llm({"hi-Deva": "धन्यवाद। आपके Rs 1,180.00 मिल गए हैं और आपके खाते में जोड़ दिए गए हैं।"})
    _, out = run_main(tmp_path, "--case", "case_03_photo_hindi")
    summary = summary_of(out)
    assert summary["cases"][0]["guard"]["verdict"] == "needs_review"
    final = next(b for b in summary["showcase"] if b["beat"] == "final_output_and_messages")
    assert "0 replies passed the rule layers" in final["evidence"]
