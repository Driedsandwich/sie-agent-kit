"""t2 tests run offline: only loopback sockets, and no real SIE is ever configured."""
import socket

import pytest


@pytest.fixture(autouse=True)
def offline_environment(monkeypatch):
    for name in ("SIE_BASE_URL", "SIE_API_KEY", "T2_EMBED_MODEL", "T2_RERANK_MODEL", "T2_CANDIDATES",
                 "T2_CAND_SOURCE"):
        monkeypatch.delenv(name, raising=False)
    original = socket.socket.connect

    def local_connect(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("t2 tests must not access the network")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_connect)
