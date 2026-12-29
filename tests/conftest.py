"""Tests never see a real Todoist token, a real Hermes home or the network."""
import socket

import pytest


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path):
    for key in ("TODOIST_API_KEY", "TODOIST_API_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    real = socket.socket.connect

    def connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1"):
            raise AssertionError(f"test tried to reach {address}")
        return real(self, address)
    monkeypatch.setattr(socket.socket, "connect", connect)
