"""SIE-backed `Transcriber`: voice notes, photos and PDFs become text through `POST /v1/extract/{model}`.

`agentkit.sie.HttpSIE` has no audio / image entry point, so this module carries a small HTTP caller of its own
(same safety rules as `HttpSIE._post`: key read from the environment per request, never stored, never in an
exception; no redirects; bounded retries). The wire format used here is written down, with sources and the
parts that are still unconfirmed, in `t1/SIE_MEDIA.md`.

Configuration lives in `domains/receivables.json` under `"media"`:
    voice_model, image_model      SIE model ids
    model_options                 {model id: {runtime options sent as params.options}}, e.g. Florence-2 needs
                                  {"task": "<OCR>"}; {"profile": "transformers"} selects a non-default profile
    pdf                           {"min_text_chars", "max_pages", "render_scale"}

Failure policy: transport and server failures raise `agentkit.sie.SIEError` (sanitised); an input that produced
no usable text (unreadable file, server-reported item error, empty text, missing optional PDF library) raises
`IntakeUnavailable`.
"""
from __future__ import annotations

import base64
import io
import json
import math
import os
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib import error, parse, request

from agentkit.sie import SIEError

from .domains import receivables
from .intake import IntakeUnavailable, Transcription

DEFAULT_ORIGIN = "https://api.superlinked.com"
RETRY_STATUSES = (429, 503)
MAX_RETRIES = 3
MAX_RETRY_WAIT_S = 60.0
MAX_MEDIA_BYTES = 24 * 1024 * 1024        # the extract request body limit is 34 MiB; base64 adds a third
AUDIO_FORMATS = {".wav": "wav", ".mp3": "mp3", ".flac": "flac", ".ogg": "ogg", ".oga": "ogg", ".opus": "ogg",
                 ".m4a": "m4a", ".aac": "aac", ".webm": "webm"}
IMAGE_FORMATS = ("png", "jpeg", "webp")
PDF_PAGE_JOIN = "\n\n"
TEXT_LAYER_MODEL = "pypdfium2:text-layer"


class _NoRedirect(request.HTTPRedirectHandler):
    # urllib can forward Authorization during a redirect; refuse to follow any.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MediaHttp:
    """POST JSON, return the decoded JSON. `opener` and `sleep` are injectable for offline tests."""

    def __init__(self, base_url: str, timeout: float = 120.0, opener: Any = None,
                 sleep: Callable[[float], None] = time.sleep):
        try:
            parts = parse.urlsplit(base_url)
            valid = (parts.scheme in ("http", "https") and parts.hostname and not parts.username
                     and not parts.password and not parts.query and not parts.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("SIE base URL must be an HTTP(S) URL without credentials, query or fragment")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = opener if opener is not None else request.build_opener(_NoRedirect())
        self._sleep = sleep

    @staticmethod
    def _retry_delay(value: str | None, attempt: int) -> float:
        if value:
            try:
                seconds = float(value)
                if math.isfinite(seconds):
                    return min(max(0.0, seconds), MAX_RETRY_WAIT_S)
            except ValueError:
                pass
        return min(float(2 ** attempt), MAX_RETRY_WAIT_S)

    def post(self, endpoint: str, payload: Mapping[str, Any]) -> Any:
        # Never retain headers or credentials on the object or in an exception; drop the original exception
        # chain and the server's body / reason text (either can echo the Authorization header).
        failure = "SIE request failed (Authorization: [REDACTED])"
        try:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            for attempt in range(MAX_RETRIES + 1):
                req = request.Request(self.base_url + endpoint, data=body, method="POST",
                                      headers={"Content-Type": "application/json", "Accept": "application/json"})
                if os.environ.get("SIE_API_KEY"):
                    req.add_header("Authorization", "Bearer " + os.environ["SIE_API_KEY"])
                try:
                    with self._opener.open(req, timeout=self.timeout) as response:
                        return json.load(response)
                except error.HTTPError as exc:
                    status = exc.code
                    delay = self._retry_delay(exc.headers.get("Retry-After") if exc.headers else None, attempt)
                    exc.close()
                    if status in RETRY_STATUSES and attempt < MAX_RETRIES:
                        self._sleep(delay)
                        continue
                    failure = f"SIE HTTP {status} (Authorization: [REDACTED])"
                    break
                finally:
                    req.remove_header("Authorization")
        except Exception:
            pass
        raise SIEError(failure) from None


def _image_format(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _as_supported_image(data: bytes) -> tuple[bytes, str]:
    """Return (bytes, format) in a format SIE documents; convert other formats through Pillow when installed."""
    fmt = _image_format(data)
    if fmt:
        return data, fmt
    try:
        from PIL import Image
    except ImportError:
        raise IntakeUnavailable("image is not PNG / JPEG / WebP and Pillow is not installed to convert it") from None
    try:
        with Image.open(io.BytesIO(data)) as img:
            out = io.BytesIO()
            img.convert("RGB").save(out, format="PNG")
    except Exception:
        raise IntakeUnavailable("image bytes could not be decoded") from None
    return out.getvalue(), "png"


def _wav_sample_rate(data: bytes) -> int | None:
    try:
        with wave.open(io.BytesIO(data)) as w:
            return int(w.getframerate())
    except (wave.Error, EOFError):
        return None


@dataclass(frozen=True)
class _Media:
    data: bytes
    suffix: str


def _text_of(body: Any, model: str) -> str:
    """Pull the text out of an extract response: `data.text` (speech models) or the entity texts (OCR models)."""
    try:
        item = body["items"][0]
    except (KeyError, IndexError, TypeError):
        raise IntakeUnavailable(f"SIE returned an unexpected response for {model}") from None
    if not isinstance(item, dict):
        raise IntakeUnavailable(f"SIE returned an unexpected response for {model}")
    if item.get("error"):
        err = item["error"] if isinstance(item["error"], dict) else {}
        raise IntakeUnavailable(f"SIE reported an item error for {model}: {str(err.get('code', 'unknown'))[:40]}")
    data = item.get("data")
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str):
        parts = [e["text"] for e in item.get("entities") or [] if isinstance(e, dict) and isinstance(e.get("text"), str)]
        text = "\n".join(parts)
    text = text.strip()
    if not text:
        raise IntakeUnavailable(f"{model} returned no text")
    return text


class SIETranscriber:
    """Implements `t1.intake.Transcriber`. `media_ref` is a path; relative paths are resolved under `media_root`
    (without a `media_root` a relative path is read from the current directory).

    `Transcription.latency_ms` is the elapsed time of the call. `processed_at` stays None unless a `now()` callable is
    given: the pipeline output is meant to be reproducible and never reads a wall clock by itself.
    """

    def __init__(self, http: MediaHttp, config: Mapping[str, Any] | None = None, media_root: str | Path | None = None,
                 clock: Callable[[], float] = time.perf_counter, now: Callable[[], str] | None = None,
                 image_http: MediaHttp | None = None):
        cfg = dict((config if config is not None else receivables.load_config()).get("media") or {})
        for key in ("voice_model", "image_model"):
            if not cfg.get(key):
                raise ValueError(f"domain config needs media.{key}")
        self.http = http
        # A second server for the image model, when speech and OCR need different SIE builds (on CPU, LightOnOCR needs
        # the transformers-5 bundle while Whisper runs in the default one). Without it both go to `http`.
        self.image_http = image_http or http
        self.voice_model: str = cfg["voice_model"]
        self.image_model: str = cfg["image_model"]
        self.model_options: dict[str, dict] = {k: dict(v) for k, v in (cfg.get("model_options") or {}).items()}
        pdf = cfg.get("pdf") or {}
        self.min_text_chars = int(pdf.get("min_text_chars", 20))
        self.max_pages = int(pdf.get("max_pages", 5))
        self.render_scale = float(pdf.get("render_scale", 2.0))
        self.media_root = Path(media_root) if media_root is not None else None
        self._clock, self._now = clock, now

    @classmethod
    def from_env(cls, config: Mapping[str, Any] | None = None, media_root: str | Path | None = None,
                 voice_model: str | None = None, image_model: str | None = None, **kw: Any) -> "SIETranscriber":
        """Build from SIE_BASE_URL / SIE_API_KEY / SIE_TIMEOUT (and SIE_IMAGE_BASE_URL for a separate OCR server).
        Model overrides replace the configured ids."""
        base = os.environ.get("SIE_BASE_URL")
        if not base and not os.environ.get("SIE_API_KEY"):
            raise IntakeUnavailable("set SIE_BASE_URL (self-hosted) or SIE_API_KEY (serverless) to transcribe media")
        cfg = json.loads(json.dumps(config if config is not None else receivables.load_config()))
        media = cfg.setdefault("media", {})
        if voice_model:
            media["voice_model"] = voice_model
        if image_model:
            media["image_model"] = image_model
        timeout = float(os.environ.get("SIE_TIMEOUT", "120"))
        http = MediaHttp(base or DEFAULT_ORIGIN, timeout=timeout)
        image_base = os.environ.get("SIE_IMAGE_BASE_URL")
        if image_base and "image_http" not in kw:
            kw["image_http"] = MediaHttp(image_base, timeout=timeout)
        return cls(http, cfg, media_root, **kw)

    # -- public ------------------------------------------------------------------------------
    def transcribe(self, form: str, media_ref: str) -> Transcription:
        if form not in ("voice", "photo", "pdf"):
            raise ValueError(f"cannot transcribe input form: {form}")
        start = self._clock()
        media = self._read(media_ref)
        text, model, source = {"voice": self._voice, "photo": self._photo, "pdf": self._pdf}[form](media)
        latency_ms = round((self._clock() - start) * 1000, 1)
        return Transcription(text, model, "unknown", self._now() if self._now else None,
                             latency_ms=latency_ms, source=source)

    # -- forms -------------------------------------------------------------------------------
    def _extract(self, model: str, item: dict) -> str:
        payload: dict[str, Any] = {"items": [item]}
        options = self.model_options.get(model)
        if options:                       # Whisper rejects unknown options, so an empty params block is never sent
            payload["params"] = {"options": dict(options)}
        http = self.image_http if model == self.image_model else self.http
        body = http.post("/v1/extract/" + parse.quote(model, safe="/"), payload)
        return _text_of(body, model)

    def _voice(self, media: _Media) -> tuple[str, str, str]:
        audio: dict[str, Any] = {"data": base64.b64encode(media.data).decode("ascii")}
        fmt = AUDIO_FORMATS.get(media.suffix)
        if fmt:
            audio["format"] = fmt
        rate = _wav_sample_rate(media.data) if fmt == "wav" else None
        if rate:                          # the server rejects a declared rate that differs from the decoded one
            audio["sample_rate"] = rate
        text = self._extract(self.voice_model, {"audio": audio})
        return text, self.voice_model, f"SIE {self.voice_model} (audio)"

    def _image_item(self, data: bytes) -> dict:
        data, fmt = _as_supported_image(data)
        return {"images": [{"data": base64.b64encode(data).decode("ascii"), "format": fmt}]}

    def _photo(self, media: _Media) -> tuple[str, str, str]:
        text = self._extract(self.image_model, self._image_item(media.data))
        return text, self.image_model, f"SIE {self.image_model} (image)"

    def _pdf(self, media: _Media) -> tuple[str, str, str]:
        try:
            import pypdfium2 as pdfium
        except ImportError:
            raise IntakeUnavailable("PDF input needs the optional library pypdfium2 (pip install pypdfium2)") from None
        try:
            pdf = pdfium.PdfDocument(media.data)
        except Exception:
            raise IntakeUnavailable("PDF could not be opened") from None
        try:
            pages = min(len(pdf), self.max_pages)
            if pages == 0:
                raise IntakeUnavailable("PDF has no pages")
            layer = []
            for i in range(pages):
                textpage = pdf[i].get_textpage()
                layer.append(textpage.get_text_range().strip())
                textpage.close()
            joined = PDF_PAGE_JOIN.join(t for t in layer if t)
            if len(joined) >= self.min_text_chars:         # a real text layer: no model call at all
                return joined, TEXT_LAYER_MODEL, "PDF text layer (no model call)"
            texts = []
            for i in range(pages):                          # one page per request: OCR adapters take one image per item
                buf = io.BytesIO()
                try:
                    pdf[i].render(scale=self.render_scale).to_pil().convert("RGB").save(buf, format="PNG")
                except ImportError:
                    raise IntakeUnavailable("rendering PDF pages needs the optional library Pillow") from None
                texts.append(self._extract(self.image_model, self._image_item(buf.getvalue())))
        finally:
            pdf.close()
        return PDF_PAGE_JOIN.join(texts), self.image_model, f"SIE {self.image_model} (PDF pages as images, {pages})"

    # -- helpers -----------------------------------------------------------------------------
    def _path(self, media_ref: str) -> Path:
        path = Path(media_ref)
        if self.media_root is not None:
            root = self.media_root.resolve()
            path = (root / path).resolve()
            if root not in path.parents:
                raise IntakeUnavailable("media reference points outside the media root")
        return path

    def _read(self, media_ref: str) -> _Media:
        path = self._path(media_ref)
        try:
            size = path.stat().st_size
            if size > MAX_MEDIA_BYTES:
                raise IntakeUnavailable(f"media file is too large ({size} bytes; limit {MAX_MEDIA_BYTES})")
            return _Media(path.read_bytes(), path.suffix.lower())
        except OSError:
            raise IntakeUnavailable("media file could not be read") from None
