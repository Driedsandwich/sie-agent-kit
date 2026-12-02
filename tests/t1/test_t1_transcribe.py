"""SIETranscriber and the media calibration, offline: a fake opener stands in for the HTTP connection."""
import base64
import io
import json
import traceback
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from agentkit.sie import SIEError
from t1 import calibrate
from t1.domains import receivables
from t1.intake import Intake, IntakeUnavailable
from t1.schema import InputItem
from t1.transcribe import MediaHttp, SIETranscriber, TEXT_LAYER_MODEL

try:
    import pypdfium2  # noqa: F401
    HAS_PDFIUM = True
except ImportError:
    HAS_PDFIUM = False
needs_pdfium = pytest.mark.skipif(not HAS_PDFIUM, reason="optional dependency pypdfium2 is not installed")

MEDIA = Path(__file__).parent / "media"
KEY = "sk-test-0123456789-DO-NOT-LEAK"
BASE = "http://sie.test:8080"


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class FakeOpener:
    """Records every request; answers from a queue of bodies (dict -> 200 JSON) or exceptions to raise."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []
        self.auth_seen = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        self.auth_seen.append(req.get_header("Authorization"))
        answer = self.answers.pop(0) if self.answers else {"items": [{"id": "item-0", "data": {"text": "ok"}}]}
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(json.dumps(answer).encode())

    @property
    def bodies(self):
        return [json.loads(r.data) for r in self.requests]


def speech(text):
    return {"model": "m", "items": [{"id": "item-0", "entities": [], "data": {"text": text, "language": "english",
                                                                           "duration_ms": 1000}}]}


def ocr(text):
    return {"model": "m", "items": [{"id": "item-0", "entities": [{"text": text, "label": "markdown", "score": 1.0}]}]}


def make(opener, config=None, **kw):
    return SIETranscriber(MediaHttp(BASE, opener=opener, sleep=lambda s: None), config, MEDIA, **kw)


def http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError(BASE + "/x", code, "reason " + KEY, headers or {}, io.BytesIO(body))


# --- request shape ----------------------------------------------------------------------------
def test_voice_request_shape(monkeypatch):
    monkeypatch.setenv("SIE_API_KEY", KEY)
    opener = FakeOpener(speech("hello there"))
    t = make(opener).transcribe("voice", "v01_en_amount_ref.wav")
    req = opener.requests[0]
    assert req.full_url == BASE + "/v1/extract/openai/whisper-large-v3-turbo"
    assert req.get_header("Accept") == "application/json" and req.get_header("Content-type") == "application/json"
    assert opener.auth_seen == ["Bearer " + KEY]            # control: the key really was sent
    body = opener.bodies[0]
    assert set(body) == {"items"}                            # no params block: Whisper rejects unknown options
    item = body["items"][0]
    assert set(item) == {"audio"} and set(item["audio"]) == {"data", "format", "sample_rate"}
    assert item["audio"]["format"] == "wav" and item["audio"]["sample_rate"] == 16000
    assert base64.b64decode(item["audio"]["data"]) == (MEDIA / "v01_en_amount_ref.wav").read_bytes()
    assert (t.text, t.model) == ("hello there", "openai/whisper-large-v3-turbo")
    assert t.latency_ms is not None and t.processed_at is None and "whisper" in t.source   # no wall clock by default


def test_photo_request_shape_and_ocr_text():
    opener = FakeOpener(ocr("Rs. 7,850"))
    t = make(opener).transcribe("photo", "p01_upi_success.png")
    assert opener.requests[0].full_url == BASE + "/v1/extract/lightonai/LightOnOCR-2-1B%3Atransformers"
    item = opener.bodies[0]["items"][0]
    assert set(item) == {"images"} and set(item["images"][0]) == {"data", "format"}
    assert item["images"][0]["format"] == "png"
    assert base64.b64decode(item["images"][0]["data"]) == (MEDIA / "p01_upi_success.png").read_bytes()
    assert (t.text, t.model) == ("Rs. 7,850", "lightonai/LightOnOCR-2-1B:transformers")
    assert "Authorization" not in opener.requests[0].headers and opener.auth_seen == [None]   # no key, no header


def test_jpeg_is_sniffed_from_bytes_not_name(tmp_path):
    data = (MEDIA / "p03_camera_jpeg.jpg").read_bytes()
    (tmp_path / "shot.bin").write_bytes(data)
    opener = FakeOpener(ocr("x"))
    SIETranscriber(MediaHttp(BASE, opener=opener), None, tmp_path).transcribe("photo", "shot.bin")
    assert opener.bodies[0]["items"][0]["images"][0]["format"] == "jpeg"


# --- model names and options come from the domain config ---------------------------------------
def test_default_models_come_from_the_domain_config():
    cfg = receivables.load_config()["media"]
    t = make(FakeOpener())
    assert (t.voice_model, t.image_model) == (cfg["voice_model"], cfg["image_model"])
    assert (cfg["voice_model"], cfg["image_model"]) == ("openai/whisper-large-v3-turbo", "lightonai/LightOnOCR-2-1B:transformers")


def test_other_models_and_per_model_options_are_used():
    cfg = {"media": {"voice_model": "nvidia/parakeet-tdt-0.6b-v3", "image_model": "microsoft/Florence-2-base",
                     "model_options": {"microsoft/Florence-2-base": {"task": "<OCR>"}}}}
    opener = FakeOpener(speech("a"), ocr("b"))
    t = make(opener, cfg)
    t.transcribe("voice", "v02_en_promise.wav")
    t.transcribe("photo", "p02_bank_alert.png")
    assert opener.requests[0].full_url.endswith("/v1/extract/nvidia/parakeet-tdt-0.6b-v3")
    assert opener.requests[1].full_url.endswith("/v1/extract/microsoft/Florence-2-base")
    assert "params" not in opener.bodies[0]
    assert opener.bodies[1]["params"] == {"options": {"task": "<OCR>"}}


def test_from_env_overrides_models_and_needs_a_server(monkeypatch):
    with pytest.raises(IntakeUnavailable):
        SIETranscriber.from_env()
    monkeypatch.setenv("SIE_BASE_URL", BASE)
    t = SIETranscriber.from_env(voice_model="ibm-granite/granite-speech-5.0-2b", image_model="zai-org/GLM-OCR")
    assert (t.voice_model, t.image_model) == ("ibm-granite/granite-speech-5.0-2b", "zai-org/GLM-OCR")
    assert t.http.base_url == BASE
    with pytest.raises(ValueError):
        make(FakeOpener(), {"media": {"voice_model": "only-one"}})


# --- the key never reaches an exception --------------------------------------------------------
@pytest.mark.parametrize("failure", [
    http_error(500, ("server says " + KEY).encode(), {"Retry-After": "x " + KEY}),
    urllib.error.URLError("unreachable " + KEY),
    OSError(KEY),
])
def test_key_never_appears_in_errors(monkeypatch, failure):
    monkeypatch.setenv("SIE_API_KEY", KEY)
    opener = FakeOpener(failure)
    with pytest.raises(SIEError) as info:
        make(opener).transcribe("voice", "v02_en_promise.wav")
    assert opener.auth_seen == ["Bearer " + KEY]            # control: the key was on the wire for this very call
    exc = info.value
    rendered = [str(exc), repr(exc), "".join(traceback.format_exception(exc))]
    assert all(KEY not in r for r in rendered) and exc.__cause__ is None
    assert "Authorization" not in opener.requests[0].headers                  # removed from the request after sending


def test_busy_server_is_retried_then_succeeds_and_gives_up():
    sleeps = []
    opener = FakeOpener(http_error(429, headers={"Retry-After": "3"}), http_error(503), speech("fine"))
    t = SIETranscriber(MediaHttp(BASE, opener=opener, sleep=sleeps.append), None, MEDIA)
    assert t.transcribe("voice", "v02_en_promise.wav").text == "fine"
    assert sleeps == [3.0, 2.0] and len(opener.requests) == 3
    opener = FakeOpener(*[http_error(503) for _ in range(9)])
    with pytest.raises(SIEError, match="HTTP 503"):
        SIETranscriber(MediaHttp(BASE, opener=opener, sleep=lambda s: None), None, MEDIA).transcribe(
            "voice", "v02_en_promise.wav")
    assert len(opener.requests) == 4                         # first try plus three retries


def test_base_url_with_credentials_or_query_is_refused():
    for bad in ("http://user:pw@host", "http://host/?k=v", "ftp://host", "not a url"):
        with pytest.raises(ValueError):
            MediaHttp(bad)


# --- responses that carry no text are failures, not empty successes ---------------------------
def test_item_error_empty_text_and_odd_bodies_raise():
    err = {"items": [{"id": "item-0", "error": {"code": "INVALID_INPUT", "message": "x " + KEY}}]}
    for body in (err, speech("   "), {"items": []}, {"nope": 1}, {"items": [{"id": "i", "entities": []}]}):
        with pytest.raises(IntakeUnavailable) as info:
            make(FakeOpener(body)).transcribe("voice", "v02_en_promise.wav")
        assert KEY not in str(info.value)


def test_missing_and_escaping_paths_and_unknown_form():
    t = make(FakeOpener())
    with pytest.raises(IntakeUnavailable):
        t.transcribe("voice", "does_not_exist.wav")
    with pytest.raises(IntakeUnavailable):
        t.transcribe("voice", "../expected.json")
    with pytest.raises(ValueError):
        t.transcribe("video", "v01_en_amount_ref.wav")


def test_undecodable_image_is_refused(tmp_path):
    (tmp_path / "junk.png.txt").write_bytes(b"not an image")
    with pytest.raises(IntakeUnavailable):
        SIETranscriber(MediaHttp(BASE, opener=FakeOpener()), None, tmp_path).transcribe("photo", "junk.png.txt")


# --- PDF: text layer first, page images only when there is none --------------------------------
@needs_pdfium
def test_pdf_with_text_layer_makes_no_http_call():
    opener = FakeOpener()
    t = make(opener).transcribe("pdf", "d01_invoice_text.pdf")
    assert opener.requests == []
    assert t.model == TEXT_LAYER_MODEL and "18,500.00" in t.text and "601234567893" in t.text


@needs_pdfium
def test_pdf_without_text_layer_goes_to_the_image_model_once_per_page():
    opener = FakeOpener(ocr("Invoice total: Rs. 9,600.00"))
    t = make(opener).transcribe("pdf", "d02_invoice_scan.pdf")
    assert len(opener.requests) == 1
    assert opener.requests[0].full_url.endswith("/v1/extract/lightonai/LightOnOCR-2-1B%3Atransformers")
    image = opener.bodies[0]["items"][0]["images"][0]
    assert image["format"] == "png" and base64.b64decode(image["data"]).startswith(b"\x89PNG")
    assert t.model == "lightonai/LightOnOCR-2-1B:transformers" and "9,600.00" in t.text


@needs_pdfium
def test_pdf_page_cap_and_garbage_pdf(tmp_path):
    from PIL import Image
    pages = [Image.new("RGB", (200, 100), c) for c in ((255, 255, 255), (250, 250, 250), (240, 240, 240))]
    pages[0].save(tmp_path / "three.pdf", save_all=True, append_images=pages[1:])
    cfg = {"media": {**receivables.load_config()["media"], "pdf": {"max_pages": 2, "min_text_chars": 20}}}
    opener = FakeOpener(ocr("page one"), ocr("page two"))
    t = SIETranscriber(MediaHttp(BASE, opener=opener), cfg, tmp_path).transcribe("pdf", "three.pdf")
    assert len(opener.requests) == 2 and t.text == "page one\n\npage two"
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-garbage")
    with pytest.raises(IntakeUnavailable):
        SIETranscriber(MediaHttp(BASE, opener=FakeOpener()), None, tmp_path).transcribe("pdf", "bad.pdf")


def test_latency_is_measured_with_the_injected_clock():
    t = make(FakeOpener(speech("x")), clock=iter([0.0, 1.25]).__next__)
    assert t.transcribe("voice", "v02_en_promise.wav").latency_ms == 1250.0


@needs_pdfium
def test_pdf_render_without_pillow_says_so(monkeypatch):
    import pypdfium2

    def no_pillow(self, *a, **k):
        raise ImportError("no pillow")
    monkeypatch.setattr(pypdfium2.PdfBitmap, "to_pil", no_pillow)
    with pytest.raises(IntakeUnavailable, match="Pillow"):
        make(FakeOpener()).transcribe("pdf", "d02_invoice_scan.pdf")


def test_pdf_without_the_optional_library_says_so(monkeypatch):
    import builtins
    real = builtins.__import__

    def refuse(name, *a, **k):
        if name == "pypdfium2":
            raise ImportError("no pypdfium2")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", refuse)
    with pytest.raises(IntakeUnavailable, match="pypdfium2"):
        make(FakeOpener()).transcribe("pdf", "d01_invoice_text.pdf")


# --- wiring into Intake ------------------------------------------------------------------------
def test_intake_uses_the_transcriber_and_records_where_the_text_came_from():
    opener = FakeOpener(speech("Maine aaj 5000 rupaye bhej diye hain"))
    t = make(opener, now=lambda: "2026-11-20T00:00:00Z")
    info = Intake(transcriber=t).read(InputItem("v1", "voice", "voice_note", media_ref="v03_hinglish.wav"))
    assert (info.method, info.model, info.processed_at) == ("sie", "openai/whisper-large-v3-turbo", "2026-11-20T00:00:00Z")
    assert info.language == "hi-Latn" and "whisper" in info.note and "ms" not in info.note   # timing is not put in the output


def test_pipeline_runs_end_to_end_on_a_transcribed_photo_and_stays_reproducible():
    """Pipeline.process -> schema validation with the SIE path; two runs give identical JSON (no timing, no clock)."""
    from agentkit.sie import StubSIE
    from t1.pipeline import build_demo_pipeline
    from t1.schema import validate_output
    item = InputItem("p-live", "photo", "payment_screenshot", media_ref="p01_upi_success.png", received_on="2025-02-12")
    outs = []
    for _ in range(2):
        pipe = build_demo_pipeline(sie=StubSIE())
        pipe.intake = Intake(transcriber=make(FakeOpener(ocr("Payment Successful Rs. 7,850 UPI Ref No 301234567891"))))
        out = pipe.process(item).to_json()
        validate_output(out)
        outs.append(json.dumps(out, sort_keys=True, ensure_ascii=False))
    assert outs[0] == outs[1]
    data = json.loads(outs[0])
    assert data["intake"]["method"] == "sie" and data["intake"]["model"] == "lightonai/LightOnOCR-2-1B:transformers"
    assert data["record"]["amount_paise"] == 785000 and data["record"]["reference"] == "301234567891"
    assert "latency" not in outs[0]


# --- fixtures and media calibration ------------------------------------------------------------
def _meta():
    return json.loads((MEDIA / "expected.json").read_text(encoding="utf-8"))


def test_fixture_files_exist_are_small_and_cover_every_form():
    meta = _meta()
    sizes = [(MEDIA / r["file"]).stat().st_size for r in meta["items"]]
    assert sum(sizes) <= 3 * 1024 * 1024 and meta["total_bytes"] == sum(sizes)
    assert {r["form"] for r in meta["items"]} == {"voice", "photo", "pdf"}
    assert meta["label_source"] == "author" and len({r["id"] for r in meta["items"]}) == len(meta["items"])
    assert {r["text_layer"] for r in meta["items"] if r["form"] == "pdf"} == {True, False}
    for r in meta["items"]:
        if r["form"] == "voice":
            assert (MEDIA / r["file"]).read_bytes()[:4] == b"RIFF"


def test_written_truth_text_yields_the_expected_amount_and_reference():
    """If the written truth did not parse to the expected values, a miss could not be blamed on the model."""
    from agentkit.trace import MemoryTraceSink
    from t1.extract import Extractor
    for r in _meta()["items"]:
        rec, _ = Extractor().extract(r["id"], r["text"], date(2026, 11, 20), MemoryTraceSink(), "t", 0)
        assert rec.amount_paise == r["amount_paise"], r["id"]
        assert rec.reference == r["reference"], r["id"]


def test_char_error_rate_and_edit_distance():
    assert calibrate.edit_distance("kitten", "sitting") == 3
    assert calibrate.char_error_rate("Rs. 5,000!", "rs 5000") == 0.0          # punctuation and case are ignored
    assert calibrate.char_error_rate("rs 5000", "rs 5200") == 1 / 7
    assert calibrate.char_error_rate("", "abc") == 1.0
    assert calibrate.char_error_rate("नमस्ते मैं", "नमस्ते  मैं") == 0.0


class ScriptedTranscriber:
    voice_model, image_model, model_options = "v-model", "i-model", {}

    def __init__(self, texts, fail=()):
        self.texts, self.fail, self.calls = texts, set(fail), []

    def transcribe(self, form, ref):
        self.calls.append(ref)
        if ref in self.fail:
            raise IntakeUnavailable("scripted failure")
        from t1.intake import Transcription
        return Transcription(self.texts[ref], "v-model" if form == "voice" else "i-model", latency_ms=10.0, source="s")


def test_calibrate_media_scores_misses_and_failures_separately():
    rows = _meta()["items"]
    texts = {r["file"]: r["text"] for r in rows}
    texts["p01_upi_success.png"] = "Rs. 7,580 UPI Ref No 301234567891"          # wrong amount, right reference
    texts["v01_en_amount_ref.wav"] = "I sent 5000 rupees. Reference 4 0 1 2 3 4 5 6 7 8 9 0"   # spaced digits
    report = calibrate.calibrate_media(ScriptedTranscriber(texts, fail={"d02_invoice_scan.pdf"}), rows)
    by_id = {r["id"]: r for r in report["rows"]}
    assert report["n_rows"] == len(rows) and report["n_errors"] == 1
    assert "error" in by_id["d02_invoice_scan"] and "cer" not in by_id["d02_invoice_scan"]
    assert by_id["p01_upi_success"]["amount_ok"] is False and by_id["p01_upi_success"]["reference_ok"] is True
    v = by_id["v01_en_amount_ref"]
    assert v["amount_ok"] is True and v["reference_ok"] is False and v["reference_digits_in_text"] is True
    assert by_id["d01_invoice_text"]["cer"] == 0.0
    assert report["overall"]["n"] == len(rows) - 1 and report["overall"]["amount_ok"] == len(rows) - 2
    assert set(report["by_form"]) == {"voice", "photo", "pdf"} and set(report["by_model"]) == {"v-model", "i-model"}


def test_calibrate_media_warms_each_model_once_before_the_timed_pass():
    rows = _meta()["items"]
    t = ScriptedTranscriber({r["file"]: r["text"] for r in rows})
    calibrate.calibrate_media(t, rows)
    voice_files = [r["file"] for r in rows if r["form"] == "voice"]
    assert t.calls[:2] == [voice_files[0], "p01_upi_success.png"] and len(t.calls) == len(rows) + 2


def test_calibrate_media_cli_refuses_to_run_without_a_server(capsys):
    with pytest.raises(SystemExit) as info:
        calibrate.main(["media"])
    assert "real SIE server" in str(info.value)


def test_calibrate_media_cli_end_to_end_with_a_fake_server(monkeypatch, tmp_path):
    """The command wires config, fixtures and scoring together; only the HTTP connection is fake."""
    monkeypatch.setenv("SIE_BASE_URL", BASE)
    truth = {}
    for r in _meta()["items"]:
        truth[r["file"]] = r["text"]
    sent = []

    class ByFile(FakeOpener):
        def open(self, req, timeout=None):
            self.requests.append(req)
            item = json.loads(req.data)["items"][0]
            blob = base64.b64decode((item.get("audio") or item["images"][0])["data"])
            sent.append(req.full_url)
            for file, text in truth.items():
                if (MEDIA / file).read_bytes() == blob:
                    return FakeResponse(json.dumps(speech(text) if "audio" in item else ocr(text)).encode())
            return FakeResponse(json.dumps(ocr(truth["d02_invoice_scan.pdf"])).encode())   # a rendered PDF page

    import t1.transcribe as tr
    monkeypatch.setattr(tr.request, "build_opener", lambda *a, **k: ByFile())
    out = tmp_path / "report.json"
    assert calibrate.main(["media", "--out", str(out), "--voice-model", "nvidia/parakeet-tdt-0.6b-v3"]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["voice_model"] == "nvidia/parakeet-tdt-0.6b-v3" and report["image_model"] == "lightonai/LightOnOCR-2-1B:transformers"
    assert any(u.endswith("/v1/extract/nvidia/parakeet-tdt-0.6b-v3") for u in sent)
    if HAS_PDFIUM:
        assert report["n_errors"] == 0 and report["overall"]["amount_ok"] == report["n_rows"]


def test_image_model_can_use_its_own_server(monkeypatch):
    """SIE_IMAGE_BASE_URL sends photo OCR to a second server; speech stays on SIE_BASE_URL."""
    monkeypatch.setenv("SIE_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("SIE_IMAGE_BASE_URL", "http://127.0.0.1:2")
    t = SIETranscriber.from_env()
    assert t.http.base_url.endswith(":1") and t.image_http.base_url.endswith(":2")
    monkeypatch.delenv("SIE_IMAGE_BASE_URL")
    t = SIETranscriber.from_env()
    assert t.image_http is t.http
