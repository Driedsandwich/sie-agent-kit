"""Core tests may contact only their loopback fake HTTP servers."""
import socket

import pytest


@pytest.fixture(autouse=True)
def offline_environment(monkeypatch):
    monkeypatch.delenv("SIE_BASE_URL", raising=False)
    monkeypatch.delenv("SIE_API_KEY", raising=False)
    original = socket.socket.connect

    def local_connect(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("Core tests must not access the internet")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_connect)
