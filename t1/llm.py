"""Large-LLM port: an OpenAI-compatible HTTP client and a scripted stand-in for tests.

The client reads `T1_LLM_BASE_URL`, `T1_LLM_API_KEY` and `T1_LLM_MODEL` from the environment at
call time. The key is never stored on the object, logged, traced, or put into an exception message.
"""
from __future__ import annotations

import json
import os
from typing import Callable, Mapping, Protocol, Sequence
from urllib import error, parse, request

Messages = Sequence[Mapping[str, str]]


class LLMError(RuntimeError):
    """Sanitised failure; carries no server body and no credentials."""


class LLM(Protocol):
    model: str

    def complete(self, messages: Messages, max_tokens: int = 512) -> str: ...


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAICompatLLM:
    """POST {base_url}/chat/completions with a Bearer key taken from the environment."""

    def __init__(self, base_url: str | None = None, model: str | None = None, timeout: float = 60.0):
        base = base_url or os.environ.get("T1_LLM_BASE_URL", "")
        parts = parse.urlsplit(base)
        if not (parts.scheme in ("http", "https") and parts.hostname and not parts.username
                and not parts.password and not parts.query and not parts.fragment):
            raise ValueError("LLM base URL must be an HTTP(S) URL without credentials, query or fragment")
        self.base_url = base.rstrip("/")
        self.model = model or os.environ.get("T1_LLM_MODEL", "")
        if not self.model:
            raise ValueError("set T1_LLM_MODEL or pass model=")
        self.timeout = timeout
        self._opener = request.build_opener(_NoRedirect())

    def complete(self, messages: Messages, max_tokens: int = 512) -> str:
        body = json.dumps({"model": self.model, "messages": [dict(m) for m in messages],
                           "max_tokens": max_tokens, "temperature": 0}, allow_nan=False).encode("utf-8")
        req = request.Request(self.base_url + "/chat/completions", data=body, method="POST",
                              headers={"Content-Type": "application/json", "Accept": "application/json"})
        key = os.environ.get("T1_LLM_API_KEY")
        if key:
            req.add_header("Authorization", "Bearer " + key)
        failure = "LLM request failed (Authorization: [REDACTED])"
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                data = json.load(response)
            content = data["choices"][0]["message"]["content"]
            if isinstance(content, str):
                return content
            failure = "Invalid LLM response"
        except error.HTTPError as exc:
            failure = f"LLM HTTP {exc.code} (Authorization: [REDACTED])"
            exc.close()
        except Exception:
            pass
        finally:
            req.remove_header("Authorization")
        raise LLMError(failure) from None


class ScriptedLLM:
    """Deterministic stand-in. `script` is a list of (substring, answer) pairs or a callable.

    The first pair whose substring occurs in the concatenated user/system text wins; otherwise
    `default` is returned. Calls are recorded so tests can assert on what would have been sent.
    """

    def __init__(self, script: Sequence[tuple[str, str]] | Callable[[Messages], str] = (),
                 default: str = "{}", model: str = "scripted-llm"):
        self.script, self.default, self.model = script, default, model
        self.calls: list[list[dict]] = []

    def complete(self, messages: Messages, max_tokens: int = 512) -> str:
        self.calls.append([dict(m) for m in messages])
        if callable(self.script):
            return self.script(messages)
        blob = "\n".join(m.get("content", "") for m in messages)
        for needle, answer in self.script:
            if needle in blob:
                return answer
        return self.default


def from_env() -> LLM | None:
    """A real client when T1_LLM_BASE_URL and T1_LLM_MODEL are set, otherwise None (no LLM tier)."""
    if os.environ.get("T1_LLM_BASE_URL") and os.environ.get("T1_LLM_MODEL"):
        return OpenAICompatLLM()
    return None
