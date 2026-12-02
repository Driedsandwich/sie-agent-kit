"""Input door: typed text, voice notes, photos and PDFs all end up as text plus provenance.

`agentkit.sie.SIE` has no audio / image / PDF entry point. Non-text inputs are read from files produced
by a batch pre-processing run (the file records which model produced the text and when) or through a
`Transcriber` supplied by the caller; `t1.transcribe.SIETranscriber` is the SIE-backed one.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Protocol

from .schema import FORMS, InputItem, IntakeInfo

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")
_HINGLISH_MARKERS = frozenset("""
kal aaj abhi nahi nahin hai hain hu hun ho raha rahi rahe bhej bheja bhejna bhejunga dunga denge
de do dena aadha maal paisa paise rupaye rupaiye ji bhai se ko ka ki ke mein me tak baad phir
kar karna karunga karenge toh to aur kya kyun kyon bol baat dekh dekhta shok
""".split())


def detect_language(text: str) -> str:
    """Script-based language guess: Devanagari -> hi-Deva, romanised Hindi markers -> hi-Latn."""
    deva, latin = len(_DEVANAGARI.findall(text)), len(_LATIN.findall(text))
    if deva and deva >= latin * 0.5:
        return "hi-Deva"
    words = re.findall(r"[a-z]+", text.lower())
    if sum(w in _HINGLISH_MARKERS for w in words) >= 2:
        return "hi-Latn"
    return "en" if latin else "unknown"


class IntakeUnavailable(RuntimeError):
    """No text could be produced for a non-text input."""


@dataclass(frozen=True)
class Transcription:
    text: str
    model: str
    language: str = "unknown"
    processed_at: str | None = None
    latency_ms: float | None = None      # wall time of the transcription call(s), set by SIETranscriber
    source: str = ""                     # which SIE model (or the PDF text layer) produced the text


class Transcriber(Protocol):
    """Turns a voice / photo / PDF reference into text. Supplied by the caller."""

    def transcribe(self, form: str, media_ref: str) -> Transcription: ...


class PreprocessedStore:
    """Reads results of a batch pre-processing run.

    Each JSON file holds: item_id, form, text, language (optional), model, processed_at, and
    optionally runtime / note. `processed_at` is copied through as data and never compared with a clock.
    """

    def __init__(self, directory: str | Path | None = None, entries: Mapping[str, Mapping] | None = None):
        self._entries: dict[str, dict] = {k: dict(v) for k, v in (entries or {}).items()}
        if directory is not None:
            for path in sorted(Path(directory).glob("*.json")):
                data = json.loads(path.read_text(encoding="utf-8"))
                self._entries[data["item_id"]] = data

    def get(self, item_id: str) -> dict | None:
        return self._entries.get(item_id)

    def __len__(self) -> int:
        return len(self._entries)


class Intake:
    def __init__(self, store: PreprocessedStore | None = None, transcriber: Transcriber | None = None):
        self.store = store
        self.transcriber = transcriber

    def read(self, item: InputItem) -> IntakeInfo:
        if item.form not in FORMS:
            raise ValueError(f"unsupported input form: {item.form}")
        if item.form == "text":
            if not item.text or not item.text.strip():
                raise IntakeUnavailable("text input is empty")
            language = item.language_hint if item.language_hint != "unknown" else detect_language(item.text)
            return IntakeInfo(item.id, "text", language, item.text.strip(), "direct")
        stored = self.store.get(item.id) if self.store else None
        if stored is not None:
            if stored.get("form", item.form) != item.form:
                raise IntakeUnavailable(f"pre-processed form mismatch for {item.id}")
            text = stored["text"]
            language = stored.get("language") or detect_language(text)
            return IntakeInfo(item.id, item.form, language, text.strip(), "preprocessed",
                              model=stored.get("model"), processed_at=stored.get("processed_at"),
                              note=stored.get("note", ""))
        if self.transcriber is not None and item.media_ref:
            result = self.transcriber.transcribe(item.form, item.media_ref)
            language = result.language if result.language != "unknown" else detect_language(result.text)
            return IntakeInfo(item.id, item.form, language, result.text.strip(), "sie",
                              model=result.model, processed_at=result.processed_at, note=result.source)
        raise IntakeUnavailable(
            f"no pre-processed text and no transcriber for {item.form} input {item.id}")
