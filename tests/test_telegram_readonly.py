"""Tests for the read-only Telegram account adapter, using mocked messages only.

No real Telegram account, network or login is used:   python -m pytest tests
"""
import ast
import asyncio
import os
import re
import sys
import tempfile
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mit.telegram import secure_store as st                                 # noqa: E402
from mit.telegram import mock as telegram_account                          # noqa: E402
from mit.telegram.readonly import (AllowlistError, NotLoggedIn,      # noqa: E402
                                           ReadOnlyTelegramReader, TgMessage, _ReadOnlyClient)

PKG = ROOT / "mit"
TG = PKG / "telegram"

# Telethon methods / requests that write, touch contacts, list chats or change the account.
FORBIDDEN = [
    "send_message", "send_file", "forward_messages", "edit_message", "delete_messages", "pin_message",
    "unpin_message", "send_read_acknowledge", "mark_read", "send_reaction", "get_dialogs", "iter_dialogs",
    "get_participants", "iter_participants", "get_contacts", "add_event_handler",
    "log_out", "sign_up", "edit_admin", "edit_permissions", "kick_participant", "upload_file",
    "download_media", "download_profile_photo", "get_drafts", "iter_drafts",
    "JoinChannelRequest", "LeaveChannelRequest", "ImportChatInviteRequest", "UpdateProfileRequest",
    "UpdateUsernameRequest", "SendReactionRequest", "DeleteHistoryRequest", "SendMessageRequest",
    "ForwardMessagesRequest", "GetContactsRequest", "ImportContactsRequest", "GetDialogsRequest",
    "functions.contacts", "functions.account", "functions.messages", "functions.channels",
]
# method calls that are only dangerous on a Telegram client object
FORBIDDEN_CALLS = [r"\.on\(", r"\.action\(", r"\.start\(", r"\bevents\.", r"\.conversation\(", r"\.loop\b"]
# Auth calls are allowed only in the login tool; the run-time adapter has none.
AUTH_ONLY_IN_LOGIN = ["send_code_request", "sign_in", "get_entity", "session.save"]
TELETHON_ALLOWED_FILES = {"readonly.py", "login.py", "guard.py"}


def _src(path):
    return path.read_text(encoding="utf-8")


def _code_only(path):
    """Source without comments and docstrings, so the scan checks real code."""
    tree = ast.parse(_src(path))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(getattr(first, "value", None), ast.Constant) \
                    and isinstance(first.value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return ast.unparse(tree)


# ---------------------------------------------------------------- static checks
def test_no_forbidden_telegram_calls_anywhere_in_package():
    bad = []
    for py in PKG.rglob("*.py"):
        code = _code_only(py)
        for tok in FORBIDDEN:
            if re.search(r"\b" + re.escape(tok) + r"\b", code):
                bad.append(f"{py.relative_to(ROOT)}: {tok}")
        if "telethon" in code or py.name in TELETHON_ALLOWED_FILES:
            for rx in FORBIDDEN_CALLS:
                if re.search(rx, code):
                    bad.append(f"{py.relative_to(ROOT)}: {rx}")
    assert not bad, "forbidden Telegram calls found:\n" + "\n".join(bad)


def test_telethon_imported_only_in_the_telegram_modules():
    bad = [str(p.relative_to(ROOT)) for p in PKG.rglob("*.py")
           if re.search(r"^\s*(from|import)\s+telethon", _src(p), re.M)
           and not (p.parent == TG and p.name in TELETHON_ALLOWED_FILES)]
    assert not bad, f"telethon imported outside the adapter/login: {bad}"


def test_telethon_internals_are_only_touched_by_the_guard():
    """Code outside guard.py may not reach under the guarded client or load Telethon indirectly."""
    inside = ["_sender", "_send_queue", "_call", "MTProtoSender", "RequestState", "import_module", "__import__"]
    bad = [f"{p.relative_to(ROOT)}: {t}" for p in PKG.rglob("*.py") if p != TG / "guard.py"
           for t in inside if re.search(r"\b" + t + r"\b", _code_only(p))]
    assert not bad, bad


def test_runtime_adapter_has_no_auth_or_lookup_calls():
    code = _code_only(TG / "readonly.py")
    found = [t for t in AUTH_ONLY_IN_LOGIN if t in code]
    assert not found, f"adapter must not log in or look up entities: {found}"


def test_adapter_calls_only_the_allowed_client_methods():
    tree = ast.parse(_src(TG / "readonly.py"))
    called = {n.func.attr for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and isinstance(n.func.value, ast.Name) and n.func.value.id == "client"}
    # post_file: one image or PDF of a pinned channel's post, approved by the owner on 1 Jan 2027
    assert called <= {"connect", "disconnect", "is_user_authorized", "iter_messages", "post_file"}, called


def test_no_secrets_printed_or_logged():
    """No print()/log call may pass a variable that holds a secret (literal text is fine)."""
    secret = {"phone", "code", "pw", "password", "api_hash", "session", "creds", "sent", "raw", "j"}
    for name in ("login.py", "readonly.py", "secure_store.py", "guard.py", "mock.py"):
        tree = ast.parse(_src(TG / name))
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            f = n.func
            is_out = (isinstance(f, ast.Name) and f.id == "print") or \
                     (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in ("log", "logging"))
            if not is_out:
                continue
            used = {x.id for a in n.args for x in ast.walk(a) if isinstance(x, ast.Name)}
            used |= {x.attr for a in n.args for x in ast.walk(a) if isinstance(x, ast.Attribute)}
            assert not (used & secret), f"{name} line {n.lineno}: may print a secret ({used & secret})"


def test_gitignore_keeps_secrets_out():
    gi = _src(ROOT / ".gitignore")
    for pat in ("*.session", "*.dpapi", "telegram_credentials*", "telegram_allowlist*"):
        assert pat in gi, f".gitignore must contain {pat}"


# ---------------------------------------------------------------- mocks
class FakeMsg(SimpleNamespace):
    pass


class FakeClient:
    """Mimics the four Telethon calls; records every attribute that is touched."""
    def __init__(self, messages_by_peer, authorized=True):
        self.messages_by_peer = messages_by_peer
        self.authorized = authorized
        self.touched = []

    def __getattribute__(self, name):
        if not name.startswith("_") and name not in ("messages_by_peer", "authorized", "touched"):
            object.__getattribute__(self, "touched").append(name)
        return object.__getattribute__(self, name)

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return self.authorized

    def iter_messages(self, peer, limit, min_id):
        msgs = [m for m in self.messages_by_peer.get(peer, []) if m.id > min_id][:limit]

        async def gen():
            for m in msgs:
                yield m
        return gen()

    async def send_message(self, *a, **k):          # must never be reachable
        raise AssertionError("send_message was called")


def _msg(mid, channel_id, text="X CO: ORDER WIN WORTH ₹500 CRORE"):
    return FakeMsg(id=mid, peer_id=SimpleNamespace(channel_id=channel_id),
                   date=datetime(2026, 12, 31, 10, mid % 60, tzinfo=timezone.utc), message=text)


A = st.AllowedChannel("chan_a", id=111, access_hash=9, title="A")
B = st.AllowedChannel("chan_b", id=222, access_hash=8, title="B")
CREDS = st.Credentials(1, "hash", "sess")


def _reader(client, chans=(A, B)):
    return ReadOnlyTelegramReader(list(chans), creds_loader=lambda: CREDS,
                                  client_factory=lambda c: client, peer_factory=lambda ch: f"peer:{ch.id}")


# ---------------------------------------------------------------- behaviour
def test_reads_only_allowlisted_channels_and_drops_mismatched_ids():
    client = FakeClient({
        "peer:111": [_msg(1, 111), _msg(2, 999)],          # 2 claims another channel: dropped
        "peer:222": [_msg(5, 222), FakeMsg(id=6, peer_id=None, date=None, message="no peer")],  # 6 dropped
        "peer:333": [_msg(9, 333)],                        # not on the allowlist: never read
    })
    r = _reader(client)
    out = r.fetch_new()
    assert {(m.channel_id, m.message_id) for m in out} == {(111, 1), (222, 5)}
    assert r.health["telegram:chan_a"]["ok"] and r.health["telegram:chan_b"]["count"] == 1


def test_only_new_messages_on_later_polls():
    client = FakeClient({"peer:111": [_msg(1, 111)], "peer:222": []})
    r = _reader(client)
    assert len(r.fetch_new()) == 1
    client.messages_by_peer["peer:111"].append(_msg(2, 111))
    again = r.fetch_new()
    assert [m.message_id for m in again] == [2]


def test_client_only_touched_through_allowed_methods():
    client = FakeClient({"peer:111": [_msg(1, 111)], "peer:222": [_msg(3, 222)]})
    _reader(client).fetch_new()
    assert set(client.touched) <= {"connect", "disconnect", "is_user_authorized", "iter_messages"}, client.touched


def test_guard_blocks_every_other_call():
    g = _ReadOnlyClient(FakeClient({}), ["peer:111"])
    for name in ("send_message", "forward_messages", "delete_messages", "get_dialogs", "get_entity",
                 "send_code_request", "__class__x"):
        try:
            getattr(g, name)
        except PermissionError:
            continue
        raise AssertionError(f"guard allowed {name}")
    try:
        g.iter_messages("peer:999", limit=5, min_id=0)
        raise AssertionError("guard allowed a peer outside the allowlist")
    except PermissionError:
        pass
    try:
        g.iter_messages("peer:111", limit=5000, min_id=0)
        raise AssertionError("guard allowed an out-of-range limit")
    except PermissionError:
        pass
    try:
        g.x = 1
        raise AssertionError("guard allowed setting attributes")
    except PermissionError:
        pass


def test_not_logged_in_stops_without_prompting():
    client = FakeClient({}, authorized=False)
    try:
        _reader(client).fetch_new()
        raise AssertionError("expected NotLoggedIn")
    except NotLoggedIn:
        pass
    assert "iter_messages" not in client.touched


def test_empty_or_unpinned_allowlist_fails_closed():
    for chans in ([], [st.AllowedChannel("unpinned")]):
        try:
            _reader(FakeClient({}), chans)
            raise AssertionError("expected AllowlistError")
        except AllowlistError:
            pass


def test_sanitised_output_carries_no_client_or_secrets():
    names = {f.name for f in fields(TgMessage)}
    assert names == {"channel_id", "channel_username", "message_id", "time_utc", "text", "link"}
    client = FakeClient({"peer:111": [_msg(1, 111, "A\u202eB\x00C" + "z" * 5000)], "peer:222": []})
    m = _reader(client).fetch_new()[0]
    assert "\u202e" not in m.text and "\x00" not in m.text and len(m.text) <= 4000
    items = telegram_account.to_items([m], mock=True)
    assert items[0].source == "telegram:chan_a" and items[0].link == "https://t.me/chan_a/1"
    assert repr(CREDS) == "Credentials(api_id=***, api_hash=***, session=***)"


def test_store_refuses_repo_folder_and_writes_owner_only():
    old = os.environ.get("MIT_HOME")
    try:
        os.environ["MIT_HOME"] = str(ROOT / "data")
        try:
            st.home()
            raise AssertionError("store accepted a folder inside the repo")
        except st.StoreError:
            pass
        with tempfile.TemporaryDirectory() as d:
            os.environ["MIT_HOME"] = d
            st.save_allowlist([A])
            assert st.load_allowlist() == [A]
            if sys.platform != "win32":
                st.save_credentials(CREDS)
                assert st.load_credentials() == CREDS
                assert oct(os.stat(Path(d) / st.CRED_POSIX).st_mode & 0o777) == "0o600"
                assert st.delete_credentials()
    finally:
        if old is None:
            os.environ.pop("MIT_HOME", None)
        else:
            os.environ["MIT_HOME"] = old


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
