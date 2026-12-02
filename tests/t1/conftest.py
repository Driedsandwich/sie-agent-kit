"""T1 tests run offline: no sockets, no SIE or LLM environment variables."""
import socket

import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for name in ("SIE_BASE_URL", "SIE_API_KEY", "T1_LLM_BASE_URL", "T1_LLM_API_KEY", "T1_LLM_MODEL", "T1_MATCH_PROFILE"):
        monkeypatch.delenv(name, raising=False)

    def denied(*args, **kwargs):
        raise AssertionError("T1 tests must not use the network")
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)
