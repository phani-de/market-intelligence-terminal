"""The request-level guard inside the real Telethon client class, and the mock channels.

No network: a stand-in answers inside the process where Telegram would be, and
conftest.py makes any real connection an error. Telethon must be installed: if
it is missing these tests fail, they are never skipped.
"""
import asyncio
import importlib
import inspect
import pkgutil
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from telethon.extensions import BinaryReader
from telethon.network.requeststate import RequestState
from telethon.sessions import StringSession
from telethon.tl import TLRequest, alltlobjects, functions, types

from mit.telegram import guard, login, readonly
from mit.telegram import secure_store as st
from mit.telegram.mock import load_mock, mock_reader

PEER = types.InputPeerChannel(123, 456)
PINNED = [(123, 456)]
WRITES = [
    functions.messages.SendMessageRequest(peer=PEER, message="x"),
    functions.messages.ForwardMessagesRequest(from_peer=PEER, id=[1], to_peer=PEER),
    functions.messages.SendReactionRequest(peer=PEER, msg_id=1),
    functions.channels.JoinChannelRequest(channel=types.InputChannel(123, 456)),
    functions.channels.LeaveChannelRequest(channel=types.InputChannel(123, 456)),
    functions.channels.ReadHistoryRequest(channel=types.InputChannel(123, 456), max_id=1),
    functions.messages.ReadHistoryRequest(peer=PEER, max_id=1),
    functions.messages.GetDialogsRequest(offset_date=None, offset_id=0, offset_peer=types.InputPeerEmpty(), limit=10, hash=0),
    functions.contacts.GetContactsRequest(hash=0),
    functions.account.UpdateProfileRequest(first_name="x"),
    functions.messages.DeleteMessagesRequest(id=[1]),
    functions.messages.UpdatePinnedMessageRequest(peer=PEER, id=1),
    functions.channels.GetMessagesRequest(channel=types.InputChannel(123, 456), id=[1]),
]


def _client(allowed, channels=(), usernames=()):
    cls = guard.guarded_client_class(allowed, channels, usernames)
    return cls(StringSession(""), 1, "0" * 32, receive_updates=False)


@pytest.mark.parametrize("req", WRITES, ids=lambda r: type(r).__name__)
def test_reader_client_blocks_every_write_and_discovery_request(req):
    c = _client(guard.READER_REQUESTS)
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(c._call(None, req))
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(c(req))


def test_lists_of_requests_are_checked_one_by_one():
    c = _client(guard.READER_REQUESTS, PINNED)
    ok = functions.messages.GetHistoryRequest(peer=PEER, offset_id=0, offset_date=None, add_offset=0,
                                              limit=1, max_id=0, min_id=0, hash=0)
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(c._call(None, [ok, WRITES[0]]))


def test_history_read_passes_the_guard():
    ok = functions.messages.GetHistoryRequest(peer=PEER, offset_id=0, offset_date=None, add_offset=0,
                                              limit=1, max_id=0, min_id=0, hash=0)
    guard.check(ok, guard.READER_REQUESTS, PINNED)          # no exception
    with pytest.raises(guard.BlockedRequest):
        guard.check(ok, guard.READER_REQUESTS)              # no pinned channels: nothing can be read


def test_login_tool_cannot_write_either():
    for allowed in (guard.LOGIN_REQUESTS, guard.PIN_REQUESTS):
        c = _client(allowed)
        for req in WRITES:
            with pytest.raises(guard.BlockedRequest):
                asyncio.run(c._call(None, req))


def test_reader_allowlist_is_minimal():
    assert guard.READER_REQUESTS == {"GetHistoryRequest", "GetStateRequest", "GetConfigRequest"}
    assert not any(n.startswith(("Send", "Forward", "Join", "Leave", "Read", "Delete", "Update", "Edit", "Import"))
                   for n in guard.LOGIN_REQUESTS - {"SendCodeRequest"})


def test_mock_channels_go_through_the_real_reader_and_fail_closed():
    data = load_mock()
    reader, client = mock_reader(data, start=50)
    msgs = reader.fetch_new()
    got = {m.channel_username for m in msgs}
    assert "not_authorised_channel" not in got                     # never read
    assert all(m.message_id != 999999 for m in msgs)               # spoofed channel id dropped
    assert got <= {c["username"] for c in data["channels"] if c["allowlisted"]}
    assert set(client.calls) <= {"connect", "disconnect", "is_user_authorized", "iter_messages"}


def test_mock_releases_only_new_messages():
    reader, _ = mock_reader(start=2, step=2)
    first = {(m.channel_id, m.message_id) for m in reader.fetch_new()}
    second = {(m.channel_id, m.message_id) for m in reader.fetch_new()}
    assert first and second and not (first & second)


# ---------------------------------------------------------------- which chats can be read
def _history(peer, limit=20):
    return functions.messages.GetHistoryRequest(peer=peer, offset_id=0, offset_date=None, add_offset=0,
                                                limit=limit, max_id=0, min_id=0, hash=0)


OTHER_CHATS = {
    "private chat": types.InputPeerUser(5, 6),
    "private chat reusing the pinned numbers": types.InputPeerUser(123, 456),
    "saved messages": types.InputPeerSelf(),
    "basic group": types.InputPeerChat(123),
    "unpinned channel": types.InputPeerChannel(999, 456),
    "pinned id, wrong access hash": types.InputPeerChannel(123, 1),
    "empty": types.InputPeerEmpty(),
    "chat seen through a message": types.InputPeerUserFromMessage(PEER, 1, 5),
    "channel seen through a message": types.InputPeerChannelFromMessage(PEER, 1, 123),
}


def _wire(req):
    """The bytes Telethon would queue for a normal request."""
    return bytes(functions.InvokeWithoutUpdatesRequest(req))


@pytest.mark.parametrize("peer", OTHER_CHATS.values(), ids=OTHER_CHATS.keys())
def test_history_of_any_other_chat_is_refused_at_both_layers(peer):
    c = _client(guard.READER_REQUESTS, PINNED)
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(c(_history(peer)))

    async def straight_into_the_queue():
        c._sender._send_queue.append(RequestState(functions.InvokeWithoutUpdatesRequest(_history(peer))))
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(straight_into_the_queue())


def test_history_by_name_or_with_a_large_limit_is_refused():
    for req in (_history("someuser"), _history("me"), _history(123), _history(PEER, 101), _history(PEER, 0)):
        with pytest.raises(guard.BlockedRequest):
            guard.check(req, guard.READER_REQUESTS, PINNED)


# ---------------------------------------------------------------- every request Telethon knows
def _all_request_classes():
    mods = [functions] + [importlib.import_module(f"telethon.tl.functions.{m.name}")
                          for m in pkgutil.iter_modules(functions.__path__)]
    return {c for m in mods for c in vars(m).values()
            if inspect.isclass(c) and issubclass(c, TLRequest) and c is not TLRequest}


@pytest.mark.parametrize("allowed", [guard.READER_REQUESTS, guard.LOGIN_REQUESTS, guard.PIN_REQUESTS,
                                     guard.FILE_REQUESTS, guard.FILE_CONNECTION_REQUESTS],
                         ids=["reader", "sign-in", "pinning", "files", "file connection"])
def test_every_other_telethon_request_type_is_refused(allowed):
    classes = _all_request_classes()
    assert len(classes) > 500                                      # the scan really found Telethon's API
    files = guard._Files()
    files._login = b"a login being handed over"
    policy = guard.Policy(allowed, PINNED, ["somechannel"], files)
    not_refused_by_type = set()
    for cls in classes:
        try:
            policy.check(object.__new__(cls))
        except guard.BlockedRequest:
            continue
        except (AttributeError, TypeError):                        # allowed type, then its missing target was read
            pass
        not_refused_by_type.add(cls.__name__)
    assert not_refused_by_type == set(allowed)


def test_request_lists_are_exactly_as_reviewed():
    assert guard.LOGIN_REQUESTS == {"SendCodeRequest", "SignInRequest", "GetPasswordRequest", "CheckPasswordRequest",
                                    "GetStateRequest", "GetConfigRequest"}
    assert guard.PIN_REQUESTS == {"ResolveUsernameRequest", "GetStateRequest", "GetConfigRequest"}
    assert set(guard._MODULES) == (guard.READER_REQUESTS | guard.LOGIN_REQUESTS | guard.PIN_REQUESTS
                                   | guard.FILE_REQUESTS | guard.FILE_CONNECTION_REQUESTS)
    # approved by the owner on 1 Jan 2027: images and PDFs in pinned channels
    assert guard.FILE_REQUESTS == guard.READER_REQUESTS | {"GetFileRequest", "ExportAuthorizationRequest"}
    assert guard.FILE_CONNECTION_REQUESTS == {"ImportAuthorizationRequest", "GetFileRequest"}
    for name in ("SendMessageRequest", "GetDialogsRequest", "GetUsersRequest", "GetDifferenceRequest"):
        with pytest.raises(guard.BlockedRequest):
            guard.guarded_client_class({name})                     # can't be widened by the caller


def test_login_tool_cannot_read_messages_or_look_up_other_names():
    with pytest.raises(guard.BlockedRequest):
        guard.check(_history(PEER), guard.LOGIN_REQUESTS, PINNED)
    with pytest.raises(guard.BlockedRequest):
        guard.check(_history(PEER), guard.PIN_REQUESTS, PINNED)
    look = functions.contacts.ResolveUsernameRequest
    guard.check(look("SomeChannel"), guard.PIN_REQUESTS, usernames=["somechannel"])
    for bad in ("someone_else", "", None):
        with pytest.raises(guard.BlockedRequest):
            guard.check(look(bad), guard.PIN_REQUESTS, usernames=["somechannel"])


# ---------------------------------------------------------------- disguised requests
class GetHistoryRequest(functions.messages.SendMessageRequest):
    """A send with the name of an allowed request."""


class SneakyHistory(functions.messages.GetHistoryRequest):
    """An allowed request type that turns into something else when serialised."""

    def _bytes(self):
        return functions.messages.SendMessageRequest(peer=PEER, message="x", random_id=1)._bytes()


SEND = functions.messages.SendMessageRequest(peer=PEER, message="x", random_id=1)


def test_look_alike_classes_are_refused():
    fake_name = GetHistoryRequest(peer=PEER, message="x", random_id=1)
    sneaky = SneakyHistory(PEER, 0, None, 0, 20, 0, 0, 0)
    policy = guard.Policy(guard.READER_REQUESTS, PINNED)
    for req in (fake_name, sneaky):
        with pytest.raises(guard.BlockedRequest):
            policy.check(req)
        with pytest.raises(guard.BlockedRequest):
            policy.check_bytes(_wire(req))


def test_wrapped_and_malformed_messages_are_refused():
    policy = guard.Policy(guard.READER_REQUESTS, PINNED)
    ok = _history(PEER)
    policy.check_bytes(_wire(ok))                                  # the one legitimate form
    f = functions
    greeting = lambda q: f.InitConnectionRequest(1, "a", "b", "c", "en", "", "en", q)
    bad = {
        "send": _wire(SEND),
        "send behind two wrappers": _wire(f.InvokeWithoutUpdatesRequest(SEND)),
        "send after another message": _wire(f.InvokeAfterMsgRequest(1, SEND)),
        "send as a business connection": _wire(f.InvokeWithBusinessConnectionRequest("id", SEND)),
        "takeout export": _wire(f.InvokeWithTakeoutRequest(1, ok)),
        "send in a greeting": bytes(f.InvokeWithLayerRequest(alltlobjects.LAYER,
                                                             f.InvokeWithoutUpdatesRequest(greeting(SEND)))),
        "history in a greeting": bytes(f.InvokeWithLayerRequest(alltlobjects.LAYER,
                                                                f.InvokeWithoutUpdatesRequest(greeting(ok)))),
        "history that also asks for updates": bytes(ok),
        "trailing bytes": _wire(ok) + bytes(SEND),
        "cut short": _wire(ok)[:-4],
        "junk": b"\x01\x02\x03\x04junk",
        "empty": b"",
    }
    for name, data in bad.items():
        with pytest.raises(guard.BlockedRequest):
            policy.check_bytes(data)
            pytest.fail(f"accepted: {name}")


# ---------------------------------------------------------------- bypasses
def test_wrapper_does_not_hand_out_the_raw_client():
    raw = SimpleNamespace(connect=1, disconnect=1, is_user_authorized=1)
    w = readonly._ReadOnlyClient(raw, [PEER])
    for name in ("_c", "_peers", "_sender", "_call", "session", "api_hash"):
        with pytest.raises(PermissionError):
            getattr(w, name)


def test_calling_telethon_underneath_the_guarded_methods_is_refused():
    """Skip the wrapper and `_call`: use Telethon's own class and the network sender directly."""
    from telethon import TelegramClient

    async def go():
        for req in (SEND, _history(OTHER_CHATS["private chat"])):
            c = _client(guard.READER_REQUESTS, PINNED)
            c._sender._user_connected = True                       # as if connected; nothing is
            with pytest.raises(guard.BlockedRequest):
                await TelegramClient._call(c, c._sender, req)
            with pytest.raises(guard.BlockedRequest):
                c._sender.send(functions.InvokeWithoutUpdatesRequest(req))
            with pytest.raises(guard.BlockedRequest):
                c._sender.send([functions.InvokeWithoutUpdatesRequest(req)])
            assert not c._sender._send_queue._deque
    asyncio.run(go())


def test_message_changed_or_slipped_in_after_the_check_never_leaves():
    async def go():
        c = _client(guard.READER_REQUESTS, PINNED)
        q = c._sender._send_queue
        good = RequestState(functions.InvokeWithoutUpdatesRequest(_history(PEER)))
        changed = RequestState(functions.InvokeWithoutUpdatesRequest(_history(PEER)))
        slipped = RequestState(functions.InvokeWithoutUpdatesRequest(SEND))
        q.append(changed)
        changed.data = _wire(SEND)
        q._deque.append(slipped)
        q.append(good)
        batch, _ = await q.get()
        assert batch == [good]
        for s in (changed, slipped):
            assert isinstance(s.future.exception(), guard.BlockedRequest)
    asyncio.run(go())


def test_second_connections_and_policy_changes_are_refused():
    async def go():
        c = _client(guard.READER_REQUESTS, PINNED)
        with pytest.raises(guard.BlockedRequest):
            await c._call(SimpleNamespace(send=lambda *a, **k: None), _history(PEER))
        for attempt in (c._file_sender(2), c.read_post_file(123, 1), c._borrow_exported_sender(2), c._create_exported_sender(2), c._get_cdn_client(None)):
            with pytest.raises(guard.BlockedRequest):
                await attempt
    asyncio.run(go())
    p = guard.Policy(guard.READER_REQUESTS, PINNED)
    with pytest.raises(PermissionError):
        p._channels = frozenset({(1, 1)})


# ---------------------------------------------------------------- the real client, start to finish, offline
def _offline(client, answers):
    """Answer queued requests inside the process, in place of Telegram. Returns the names of what was sent."""
    sent, sender = [], client._sender
    task = []

    async def serve():
        while True:
            batch, _ = await sender._send_queue.get()
            for s in batch:
                obj = BinaryReader(s.data).tgread_object()
                while hasattr(obj, "query"):
                    obj = obj.query
                sent.append(type(obj).__name__)
                s.future.set_result(answers.get(sent[-1]))

    async def connect(connection):
        sender._user_connected = True
        # pending while connected, as after a real connection (Telethon's keepalive waits on it)
        sender._MTProtoSender__disconnected = asyncio.get_running_loop().create_future()
        task.append(asyncio.ensure_future(serve()))
        return True

    async def disconnect():
        sender._user_connected = False
        for t in task:
            t.cancel()
    sender.connect, sender.disconnect = connect, disconnect
    return sent


def test_real_client_reads_a_pinned_channel_and_sends_nothing_else():
    msg = types.Message(id=7, peer_id=types.PeerChannel(123), message="X CO: ORDER WIN",
                        date=datetime(2026, 12, 31, tzinfo=timezone.utc))
    page = types.messages.Messages(messages=[msg], topics=[], chats=[], users=[])
    log = []

    def factory(creds):
        c = readonly._real_client(creds, reader.channels)
        log.append(_offline(c, {"GetHistoryRequest": page}))
        return c
    reader = readonly.ReadOnlyTelegramReader([st.AllowedChannel("chan", 123, 456, "Chan")],
                                             creds_loader=lambda: st.Credentials(1, "0" * 32, ""), client_factory=factory)
    out = reader.fetch_new()
    assert [(m.channel_id, m.message_id, m.text) for m in out] == [(123, 7, "X CO: ORDER WIN")]
    assert log == [["GetConfigRequest", "GetStateRequest", "GetHistoryRequest"]]      # no profile, no updates


def test_real_sign_in_steps_ask_for_no_profile_or_updates():
    async def go():
        c = login._client(1, "0" * 32)
        user = types.User(id=1, access_hash=1)
        sent = _offline(c, {"SignInRequest": types.auth.Authorization(user=user)})
        await c.connect()
        await c.sign_in(phone="+10000000000", code="00000", phone_code_hash="mock")
        assert await c.is_user_authorized()
        await c.disconnect()
        assert sent == ["GetConfigRequest", "SignInRequest"]
    asyncio.run(go())


def test_pin_lookup_works_only_for_names_the_owner_added():
    async def go():
        c = login._client(1, "0" * 32, "", lookup=["somechannel"])
        chan = types.Channel(id=123, title="Some", photo=types.ChatPhotoEmpty(), date=None, access_hash=456, broadcast=True)
        sent = _offline(c, {"ResolveUsernameRequest": types.contacts.ResolvedPeer(types.PeerChannel(123), [chan], [])})
        await c.connect()
        assert (await c.get_entity("somechannel")).id == 123
        with pytest.raises(guard.BlockedRequest):
            await c.get_entity("someone_else")
        await c.disconnect()
        assert sent == ["GetConfigRequest", "ResolveUsernameRequest"]
    asyncio.run(go())


def test_account_mode_is_off_by_default(monkeypatch):
    import subprocess
    import sys
    from pathlib import Path
    monkeypatch.delenv("MIT_TELEGRAM_ACCOUNT", raising=False)
    out = subprocess.run([sys.executable, "-c", "from mit.config import Settings; print(Settings().telegram_account_enabled)"],
                         capture_output=True, text=True, cwd=Path(__file__).resolve().parent.parent)
    assert out.stdout.strip() == "False", out.stderr
