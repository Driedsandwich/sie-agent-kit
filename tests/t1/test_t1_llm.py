import io
import json
from urllib import error

import pytest

from t1 import llm


def test_from_env_is_none_without_variables(monkeypatch):
    assert llm.from_env() is None
    monkeypatch.setenv("T1_LLM_BASE_URL", "https://llm.example.invalid/v1")
    monkeypatch.setenv("T1_LLM_MODEL", "some-model")
    client = llm.from_env()
    assert client.model == "some-model" and client.base_url.endswith("/v1")


@pytest.mark.parametrize("url", ["", "ftp://x/v1", "https://user:pw@x/v1", "https://x/v1?k=1"])
def test_bad_base_urls_are_rejected(url):
    with pytest.raises(ValueError):
        llm.OpenAICompatLLM(url, model="m")


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_request_shape_and_key_is_never_exposed(monkeypatch):
    secret = "sk-test-secret-value"
    monkeypatch.setenv("T1_LLM_API_KEY", secret)
    client = llm.OpenAICompatLLM("https://llm.example.invalid/v1", model="m")
    seen = {}

    class Opener:
        def open(self, req, timeout=None):
            seen["url"], seen["auth"] = req.full_url, req.get_header("Authorization")
            seen["body"] = json.loads(req.data)
            return _Response(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode())

    client._opener = Opener()
    assert client.complete([{"role": "user", "content": "hi"}]) == "ok"
    assert seen["url"].endswith("/chat/completions") and seen["auth"] == "Bearer " + secret
    assert secret not in json.dumps(seen["body"]) and secret not in repr(vars(client))

    class Failing:
        def open(self, req, timeout=None):
            raise error.HTTPError(req.full_url, 401, "bad key " + secret, {}, io.BytesIO(b"echo " + secret.encode()))

    client._opener = Failing()
    with pytest.raises(llm.LLMError) as exc:
        client.complete([{"role": "user", "content": "hi"}])
    assert secret not in str(exc.value) and "401" in str(exc.value)


def test_scripted_llm_matches_by_substring_and_records_calls():
    fake = llm.ScriptedLLM([("alpha", "A"), ("beta", "B")], default="D")
    assert fake.complete([{"role": "user", "content": "x beta"}]) == "B"
    assert fake.complete([{"role": "user", "content": "none"}]) == "D"
    assert len(fake.calls) == 2
