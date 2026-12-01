"""Thin client over SIE (Superlinked Inference Engine).

`from_env()` returns a real client when SIE_BASE_URL (self-hosted server) or
SIE_API_KEY (SIE Serverless) is set, otherwise the deterministic StubSIE.
Keys are read from the environment only and are never logged or traced.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from functools import wraps
from typing import Any, Mapping, Protocol, Sequence
from urllib import error, parse, request

from .trace import Candidate

# Wire schemas: https://superlinked.com/docs/reference/api
# encode -> POST /v1/encode/:model; score -> POST /v1/score/:model;
# extract and classify -> POST /v1/extract/:model.
# Classification semantics: https://superlinked.com/docs/extract/relations
# SDK return types (distinct from the wire envelopes):
# https://superlinked.com/docs/reference/sdk
# generate(messages) -> POST /v1/chat/completions, as directed by:
# https://superlinked.com/docs/generate and https://superlinked.com/chat
# Source cross-reference: https://github.com/superlinked/sie
# Credential, default origin, retry headers:
# https://superlinked.com/docs/cloud/retries
# TODO: Confirm model-specific score calibration and pricing before using them
# as confidence or cost gates. This client does not invent prices or normalize
# HTTP classification scores. Not all models support every primitive.


class SIEError(RuntimeError):
    """Sanitized transport or response failure; contains no server body."""


def _measured(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        start = time.perf_counter()
        try:
            return method(self, *args, **kwargs)
        finally:
            self.last_latency_ms = (time.perf_counter() - start) * 1000
    return call


class SIE(Protocol):
    def encode(self, texts: Sequence[str], model: str) -> list[list[float]]: ...

    def score(self, query: str, documents: Sequence[str], model: str) -> list[float]: ...

    def extract(self, text: str, labels: Sequence[str], model: str) -> list[Mapping[str, Any]]: ...

    def classify(self, text: str, labels: Sequence[str], model: str) -> list[Candidate]: ...

    def generate(self, messages: Sequence[Mapping[str, str]], model: str, max_tokens: int = 256) -> str: ...


def from_env() -> SIE:
    base_url = os.environ.get("SIE_BASE_URL")
    if base_url or os.environ.get("SIE_API_KEY"):
        # CPU servers can take tens of seconds per rerank batch; SIE_TIMEOUT (seconds) raises the wait.
        return HttpSIE(base_url or "https://api.superlinked.com",
                       timeout=float(os.environ.get("SIE_TIMEOUT", "30")))
    return StubSIE()


class StubSIE:
    """Hash-based offline fixtures, not a model or a quality benchmark.

    Outputs are stable across processes. last_latency_ms measures local work;
    demos requiring reproducibility should use explicitly simulated timings.
    """

    def __init__(self, seed: int = 0) -> None:
        self.seed = seed
        self.last_latency_ms = 0.0

    def _digest(self, *parts: Any) -> bytes:
        data = json.dumps([self.seed, *parts], sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(data).digest()

    def _score(self, *parts: Any) -> float:
        return int.from_bytes(self._digest(*parts)[:8], "big") / (2**64 - 1)

    @_measured
    def encode(self, texts: Sequence[str], model: str) -> list[list[float]]:
        vectors = []
        for text in texts:
            values = [byte / 127.5 - 1 for byte in self._digest("encode", model, text)[:8]]
            norm = math.sqrt(sum(value * value for value in values))
            vectors.append([value / norm for value in values])
        return vectors

    @_measured
    def score(self, query: str, documents: Sequence[str], model: str) -> list[float]:
        return [self._score("score", model, query, document) for document in documents]

    @_measured
    def extract(self, text: str, labels: Sequence[str], model: str) -> list[Mapping[str, Any]]:
        spans = list(re.finditer(r"\S+", text))
        if not spans:
            return []
        entities = []
        for label in labels:
            digest = self._digest("extract", model, text, label)
            span = spans[int.from_bytes(digest[:4], "big") % len(spans)]
            entities.append({"text": span.group(), "label": label,
                             "start": span.start(), "end": span.end(),
                             "score": self._score("entity", model, text, label)})
        return entities

    @_measured
    def classify(self, text: str, labels: Sequence[str], model: str) -> list[Candidate]:
        scores = [(label, 0.01 + self._score("classify", model, text, label) ** 4)
                  for label in dict.fromkeys(labels)]
        total = sum(score for _, score in scores)
        return sorted((Candidate(label, score / total) for label, score in scores),
                      key=lambda candidate: (-candidate.score, candidate.label))

    @_measured
    def generate(self, messages: Sequence[Mapping[str, str]], model: str, max_tokens: int = 256) -> str:
        if max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        digest = self._digest("generate", model, [dict(m) for m in messages]).hex()
        return " ".join(["stub", digest[:16]][:max_tokens])


class _NoRedirect(request.HTTPRedirectHandler):
    # urllib can forward Authorization during a redirect. Require callers to
    # configure the final API origin, so credentials cannot follow redirects.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpSIE:
    """Standard-library JSON client. Credentials are read per request only.

    last_latency_ms includes response decoding and all rate-limit retry waits.
    The original protocol's return signatures remain unchanged. Instances are
    intended for sequential calls; latency is the most recently finished call.
    """

    def __init__(self, base_url: str, timeout: float = 30.0) -> None:
        try:
            parts = parse.urlsplit(base_url)
            valid = (parts.scheme in ("http", "https") and parts.hostname
                     and not parts.username and not parts.password
                     and not parts.query and not parts.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("SIE base URL must be an HTTP(S) URL without credentials, query or fragment")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.last_latency_ms = 0.0
        self._opener = request.build_opener(_NoRedirect())

    @staticmethod
    def _retry_delay(value: str | None, attempt: int) -> float:
        if value:
            try:
                seconds = float(value)
                if math.isfinite(seconds):
                    return max(0.0, seconds)
            except ValueError:
                pass
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                return max(0.0, date.timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                pass
        return float(2**attempt)

    def _post(self, endpoint: str, payload: Mapping[str, Any]) -> Any:
        # Never retain headers/credentials on the client or in an exception.
        # Suppress original exception chaining and discard untrusted body and
        # reason text, both of which can echo the Authorization header.
        failure = "SIE request failed (Authorization: [REDACTED])"
        try:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            for attempt in range(4):  # initial attempt plus at most three retries
                req = request.Request(self.base_url + endpoint, data=body, method="POST",
                                      headers={"Content-Type": "application/json", "Accept": "application/json"})
                if os.environ.get("SIE_API_KEY"):
                    req.add_header("Authorization", "Bearer " + os.environ["SIE_API_KEY"])
                try:
                    with self._opener.open(req, timeout=self.timeout) as response:
                        return json.load(response)
                except error.HTTPError as exc:
                    status = exc.code
                    delay = self._retry_delay(exc.headers.get("Retry-After"), attempt)
                    exc.close()
                    if status == 429 and attempt < 3:
                        time.sleep(delay)
                        continue
                    failure = f"SIE HTTP {status} (Authorization: [REDACTED])"
                    break
                finally:
                    req.remove_header("Authorization")
        except Exception:
            pass
        raise SIEError(failure) from None

    @staticmethod
    def _endpoint(operation: str, model: str) -> str:
        return f"/v1/{operation}/{parse.quote(model, safe='/')}"

    @_measured
    def encode(self, texts: Sequence[str], model: str) -> list[list[float]]:
        data = self._post(self._endpoint("encode", model), {
            "items": [{"text": text} for text in texts], "params": {"output_types": ["dense"]}})
        try:
            vectors = [[float(v) for v in item["dense"]["values"]] for item in data["items"]]
            if len(vectors) != len(texts):
                raise ValueError
            return vectors
        except (KeyError, TypeError, ValueError):
            raise SIEError("Invalid SIE encode response") from None

    @_measured
    def score(self, query: str, documents: Sequence[str], model: str) -> list[float]:
        data = self._post(self._endpoint("score", model), {
            "query": {"text": query},
            "items": [{"id": str(i), "text": text} for i, text in enumerate(documents)]})
        try:
            entries = data["scores"]
            by_id = {entry["item_id"]: float(entry["score"]) for entry in entries}
            if len(entries) != len(documents) or set(by_id) != {str(i) for i in range(len(documents))}:
                raise ValueError
            return [by_id[str(i)] for i in range(len(documents))]
        except (KeyError, TypeError, ValueError):
            raise SIEError("Invalid SIE score response") from None

    def _extract(self, text: str, labels: Sequence[str], model: str, field: str) -> list[Mapping[str, Any]]:
        data = self._post(self._endpoint("extract", model), {
            "items": [{"text": text}], "params": {"labels": list(labels)}})
        try:
            items = data["items"]
            if len(items) != 1 or "error" in items[0]:
                raise ValueError
            values = items[0][field]
            if not isinstance(values, list) or not all(isinstance(value, dict) for value in values):
                raise ValueError
            return values
        except (KeyError, IndexError, TypeError, ValueError):
            raise SIEError("Invalid SIE extract response or per-item failure") from None

    @_measured
    def extract(self, text: str, labels: Sequence[str], model: str) -> list[Mapping[str, Any]]:
        return self._extract(text, labels, model, "entities")

    @_measured
    def classify(self, text: str, labels: Sequence[str], model: str) -> list[Candidate]:
        entries = self._extract(text, labels, model, "classifications")
        try:
            return sorted((Candidate(entry["label"], float(entry["score"])) for entry in entries),
                          key=lambda candidate: (-candidate.score, candidate.label))
        except (KeyError, TypeError, ValueError):
            raise SIEError("Invalid SIE classification response") from None

    @_measured
    def generate(self, messages: Sequence[Mapping[str, str]], model: str, max_tokens: int = 256) -> str:
        if max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        data = self._post("/v1/chat/completions", {
            "model": model, "messages": [dict(message) for message in messages],
            "max_completion_tokens": max_tokens})
        try:
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError
            return content
        except (KeyError, IndexError, TypeError, ValueError):
            raise SIEError("Invalid SIE chat response") from None
