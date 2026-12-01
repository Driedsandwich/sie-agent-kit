import pytest

from t1.intake import Intake, IntakeUnavailable, PreprocessedStore, Transcription, detect_language
from t1.schema import InputItem


def test_language_detection():
    assert detect_language("Please pay Rs 500 tomorrow") == "en"
    assert detect_language("Kal tak paisa bhej dunga, aadha abhi") == "hi-Latn"
    assert detect_language("कल तक पैसे दे दूँगा") == "hi-Deva"
    assert detect_language("1234") == "unknown"


def test_typed_text_is_direct():
    info = Intake().read(InputItem("a", "text", "chat", text="  hello  "))
    assert (info.method, info.text, info.model) == ("direct", "hello", None)


def test_preprocessed_result_carries_model_and_time():
    store = PreprocessedStore(entries={"v1": {"item_id": "v1", "form": "voice", "text": "kal bhej dunga",
                                              "model": "m-x", "processed_at": "2025-01-01T00:00:00Z"}})
    info = Intake(store).read(InputItem("v1", "voice", "voice_note", media_ref="x.ogg"))
    assert (info.method, info.model, info.processed_at) == ("preprocessed", "m-x", "2025-01-01T00:00:00Z")
    assert info.language == "hi-Latn"


def test_transcriber_path_and_missing_path():
    class Fake:
        def transcribe(self, form, media_ref):
            return Transcription("hello there", "fake-asr", processed_at="t0")
    item = InputItem("p1", "photo", "screenshot", media_ref="s.png")
    assert Intake(transcriber=Fake()).read(item).method == "sie"
    with pytest.raises(IntakeUnavailable):
        Intake().read(item)


def test_form_mismatch_and_empty_text_are_errors():
    store = PreprocessedStore(entries={"v1": {"item_id": "v1", "form": "pdf", "text": "x"}})
    with pytest.raises(IntakeUnavailable):
        Intake(store).read(InputItem("v1", "voice", "voice_note"))
    with pytest.raises(IntakeUnavailable):
        Intake().read(InputItem("t", "text", "chat", text="  "))
    with pytest.raises(ValueError):
        Intake().read(InputItem("t", "video", "chat", text="x"))
