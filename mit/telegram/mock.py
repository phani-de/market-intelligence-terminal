"""Mock Telegram account for development and tests.

Replays mock/telegram_channels.json through the REAL read-only reader
(readonly.ReadOnlyTelegramReader), so the allowlist, fail-closed checks and
sanitising run exactly as they would with an account, but no Telegram client,
network, session or login is involved. Each poll releases a few more saved
posts, which makes the dashboard update as if news were arriving.
Everything produced here is flagged is_mock and shown with a MOCK DATA banner.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from .readonly import ReadOnlyTelegramReader, TgMessage
from .secure_store import AllowedChannel, Credentials

MOCK_FILE = Path(__file__).resolve().parent.parent.parent / "mock" / "telegram_channels.json"
_DUMMY = Credentials(0, "mock", "mock")


class MockTelegramClient:
    """Implements only the four calls the reader uses. Nothing else exists on it."""

    def __init__(self, data: dict, start: int = 6, step: int = 3):
        self._msgs: dict[int, list] = {}
        for ch in data["channels"]:
            self._msgs[ch["id"]] = [SimpleNamespace(id=m["id"], date=datetime.fromisoformat(m["date"]),
                                                    message=m["text"], peer_id=SimpleNamespace(channel_id=ch["id"]))
                                    for m in ch["messages"]]
        sp = data.get("spoofed")
        if sp:
            target = next(c["id"] for c in data["channels"] if c["username"] == sp["inject_into"])
            m = sp["message"]
            self._msgs[target].append(SimpleNamespace(id=m["id"], date=datetime.fromisoformat(m["date"]),
                                                      message=m["text"],
                                                      peer_id=SimpleNamespace(channel_id=sp["claims_channel_id"])))
        self._released = start
        self._step = step
        self.calls: list[str] = []

    async def connect(self):
        self.calls.append("connect")

    async def disconnect(self):
        self.calls.append("disconnect")
        self._released += self._step

    async def is_user_authorized(self):
        self.calls.append("is_user_authorized")
        return True

    def iter_messages(self, peer, limit, min_id):
        self.calls.append("iter_messages")
        cid = peer[1]
        visible = self._msgs.get(cid, [])[: self._released]
        if any(m.id == 999999 for m in self._msgs.get(cid, [])):      # spoofed message is always "new"
            visible = visible + [m for m in self._msgs[cid] if m.id == 999999 and m not in visible]
        chosen = sorted((m for m in visible if m.id > min_id), key=lambda m: -m.id)[:limit]

        async def gen():
            for m in chosen:
                yield m
        return gen()


def load_mock(path: Path = MOCK_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def mock_reader(data: dict | None = None, start: int = 6, step: int = 3,
                allowlisted: list[str] | None = None) -> tuple[ReadOnlyTelegramReader, MockTelegramClient]:
    data = data or load_mock()
    client = MockTelegramClient(data, start, step)
    chans = [AllowedChannel(c["username"], c["id"], c["access_hash"], c["title"]) for c in data["channels"]
             if c.get("allowlisted") and (allowlisted is None or c["username"] in allowlisted)]
    reader = ReadOnlyTelegramReader(chans, creds_loader=lambda: _DUMMY, client_factory=lambda c: client,
                                    peer_factory=lambda ch: ("peer", ch.id))
    return reader, client


def to_items(msgs: list[TgMessage], mock: bool):
    """TgMessage -> Item. Only sanitised fields cross this line."""
    from ..models import Item, to_ist
    items = []
    for m in msgs:
        lines = [l.strip() for l in m.text.split("\n") if l.strip()]
        head = lines[0] if lines else ""
        if head.endswith(":") and len(lines) > 1:
            head = f"{head} {lines[1]}"
        items.append(Item(source=f"telegram:{m.channel_username}", source_id=str(m.message_id),
                          time_ist=to_ist(m.time_utc), headline=head[:300], text=m.text, link=m.link,
                          extra={"channel_id": m.channel_id, "via": "mock" if mock else "account", "is_mock": mock}))
    return items
