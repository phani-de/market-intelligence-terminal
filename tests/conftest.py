import ipaddress
import os
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.pop("MIT_TELEGRAM_ACCOUNT", None)          # tests never run with account mode on


def _loopback(address) -> bool:
    if not isinstance(address, tuple):
        return True                                   # a local (Unix) socket
    try:
        return address[0] == "localhost" or ipaddress.ip_address(address[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_network_no_real_secrets(monkeypatch, tmp_path):
    """No test can reach the internet or Telegram, or see the owner's real Telegram folder."""
    monkeypatch.setenv("MIT_HOME", str(tmp_path / "telegram-home"))
    for name in ("connect", "connect_ex"):
        real = getattr(socket.socket, name)

        def guarded(self, address, _real=real):
            if not _loopback(address):
                raise AssertionError(f"a test tried to connect to {address!r}")
            return _real(self, address)
        monkeypatch.setattr(socket.socket, name, guarded)
    from telethon.network.connection.connection import Connection      # missing Telethon is an error, not a skip

    async def refuse(self, *a, **k):
        raise AssertionError("a test tried to connect to Telegram")
    monkeypatch.setattr(Connection, "connect", refuse)
