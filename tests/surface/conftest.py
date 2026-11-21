import socket

import pytest

from examples.surface_demo import build_registry


@pytest.fixture
def notes():
    return build_registry()


@pytest.fixture(autouse=True)
def localhost_only(monkeypatch):
    original = socket.socket.connect

    def connect(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("Surface tests may only connect to localhost")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
