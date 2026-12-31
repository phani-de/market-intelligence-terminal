"""The request-level guard inside the real Telethon client class, and the mock channels.

No network: requests are checked before Telethon tries to send them, and the
test never connects.
"""
import asyncio

import pytest

telethon = pytest.importorskip("telethon")
from telethon.sessions import StringSession  # noqa: E402
from telethon.tl import functions, types  # noqa: E402

from mit.telegram import guard  # noqa: E402
from mit.telegram.mock import load_mock, mock_reader  # noqa: E402

PEER = types.InputPeerChannel(123, 456)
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


def _client(allowed):
    cls = guard.guarded_client_class(allowed)
    return cls(StringSession(""), 1, "0" * 32, receive_updates=False)


@pytest.mark.parametrize("req", WRITES, ids=lambda r: type(r).__name__)
def test_reader_client_blocks_every_write_and_discovery_request(req):
    c = _client(guard.READER_REQUESTS)
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(c._call(None, req))
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(c(req))


def test_lists_of_requests_are_checked_one_by_one():
    c = _client(guard.READER_REQUESTS)
    ok = functions.messages.GetHistoryRequest(peer=PEER, offset_id=0, offset_date=None, add_offset=0,
                                              limit=1, max_id=0, min_id=0, hash=0)
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(c._call(None, [ok, WRITES[0]]))


def test_history_read_passes_the_guard():
    ok = functions.messages.GetHistoryRequest(peer=PEER, offset_id=0, offset_date=None, add_offset=0,
                                              limit=1, max_id=0, min_id=0, hash=0)
    guard.check(ok, guard.READER_REQUESTS)          # no exception


def test_login_tool_cannot_write_either():
    c = _client(guard.LOGIN_REQUESTS)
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
