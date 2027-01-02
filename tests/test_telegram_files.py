"""Downloading images and PDFs: only from posts of pinned channels, over guarded connections. Offline, mocked."""
import asyncio
from datetime import datetime, timezone

import pytest
from telethon.network.requeststate import RequestState
from telethon.tl import alltlobjects, functions as fn, types
from test_telegram_guard import PEER, PINNED, SEND, WRITES, _client, _history, _offline

from mit.telegram import guard, readonly
from mit.telegram import secure_store as st

WHEN = datetime(2026, 12, 31, tzinfo=timezone.utc)
HOME_DC = 2
PDF = b"%PDF-1.4 mock report " * 40_000                            # more than one chunk


def _doc(id=50, mime="application/pdf", name="report.pdf", size=None, dc=HOME_DC):
    return types.MessageMediaDocument(document=types.Document(
        id=id, access_hash=7, file_reference=b"ref", date=WHEN, mime_type=mime, size=len(PDF) if size is None else size,
        dc_id=dc, attributes=[types.DocumentAttributeFilename(name)]))


def _post(mid, media, chat=123):
    return types.Message(id=mid, peer_id=types.PeerChannel(chat), message="", date=WHEN, media=media)


def _page(*msgs):
    return types.messages.Messages(messages=list(msgs), topics=[], chats=[], users=[])


def _loc(media):
    d = media.document
    return types.InputDocumentFileLocation(d.id, d.access_hash, d.file_reference, "")


def _get(location, offset=0, limit=guard.CHUNK, **k):
    return fn.upload.GetFileRequest(location, offset, limit, **k)


def _policy(*msgs, allowed=guard.FILE_REQUESTS):
    files = guard._Files()
    files.note(PEER, _page(*msgs))
    return guard.Policy(allowed, PINNED, files=files), files


def test_only_files_seen_in_pinned_posts_can_be_requested():
    mine, other = _doc(50), _doc(60)
    policy, _ = _policy(_post(1, mine), _post(2, other, chat=999))      # the second claims another channel
    policy.check(_get(_loc(mine)))
    policy.check_bytes(bytes(fn.InvokeWithoutUpdatesRequest(_get(_loc(mine)))))
    wrong_hash = types.InputDocumentFileLocation(50, 8, b"ref", "")
    thumb = types.InputDocumentFileLocation(50, 7, b"ref", "m")
    for req in (_get(_loc(other)), _get(wrong_hash), _get(thumb), _get(_loc(_doc(61))),
                _get(types.InputPeerPhotoFileLocation(PEER, 1)), _get(types.InputTakeoutFileLocation()),
                _get(types.InputSecureFileLocation(50, 7)),
                _get(_loc(mine), offset=1), _get(_loc(mine), offset=guard.CHUNK * 100), _get(_loc(mine), limit=4096),
                _get(_loc(mine), cdn_supported=True), _get(_loc(mine), precise=True)):
        with pytest.raises(guard.BlockedRequest):
            policy.check(req)
        with pytest.raises(guard.BlockedRequest):
            policy.check_bytes(bytes(fn.InvokeWithoutUpdatesRequest(req)))


@pytest.mark.parametrize("media", [
    _doc(mime="application/zip", name="a.zip"), _doc(mime="application/x-msdownload", name="a.pdf.exe"),
    _doc(mime="application/octet-stream", name="a.exe"), _doc(mime="video/mp4", name="a.mp4"),
    _doc(size=guard.MAX_FILE["pdf"] + 1), _doc(size=0), types.MessageMediaContact("1", "a", "b", "", 5), None],
    ids=["zip", "program", "unknown", "video", "too large", "empty", "contact", "no file"])
def test_other_file_types_and_sizes_are_never_registered(media):
    policy, files = _policy(_post(1, media))
    assert files.get(123, 1) is None
    if isinstance(media, types.MessageMediaDocument):
        with pytest.raises(guard.BlockedRequest):
            policy.check(_get(_loc(media)))


def test_the_news_reader_itself_still_cannot_download():
    files = guard._Files()
    files.note(PEER, _page(_post(1, _doc())))
    with pytest.raises(guard.BlockedRequest):
        guard.Policy(guard.READER_REQUESTS, PINNED, files=files).check(_get(_loc(_doc())))


def test_files_client_still_refuses_writes_and_other_chats():
    c = _client(guard.FILE_REQUESTS, PINNED)
    for req in [*WRITES, _history(types.InputPeerUser(5, 6)), _history(types.InputPeerChannel(999, 1)),
                fn.auth.ExportAuthorizationRequest(4), fn.auth.ImportAuthorizationRequest(1, b"x"),
                fn.upload.SaveFilePartRequest(1, 0, b"x"), fn.auth.LogOutRequest()]:
        with pytest.raises(guard.BlockedRequest):
            asyncio.run(c(req))


def _second(files):
    return guard.Policy(guard.FILE_CONNECTION_REQUESTS, files=files, greeting="ImportAuthorizationRequest")


def _hello(query, layer=True):
    init = fn.InvokeWithoutUpdatesRequest(fn.InitConnectionRequest(1, "a", "b", "c", "en", "", "en", query))
    return bytes(fn.InvokeWithLayerRequest(alltlobjects.LAYER, init))


def test_second_connection_passes_only_its_own_login_and_allowed_files():
    _, files = _policy(_post(1, _doc(dc=4)))
    policy = _second(files)
    give = fn.auth.ImportAuthorizationRequest(9, b"exported")
    with pytest.raises(guard.BlockedRequest):
        policy.check_bytes(_hello(give))                           # nothing was exported
    files._login = bytes(give)
    policy.check_bytes(_hello(give))
    policy.check_bytes(bytes(fn.InvokeWithoutUpdatesRequest(_get(_loc(_doc(dc=4))))))
    bad = [_hello(fn.auth.ImportAuthorizationRequest(9, b"another")), _hello(SEND), _hello(fn.help.GetConfigRequest())]
    bad += [bytes(fn.InvokeWithoutUpdatesRequest(r)) for r in (_history(PEER), SEND, _get(_loc(_doc(99))),
                                                               fn.auth.ExportAuthorizationRequest(4))]
    for data in bad:
        with pytest.raises(guard.BlockedRequest):
            policy.check_bytes(data)


def _serve_file(req):
    return types.upload.File(types.storage.FilePdf(), 0, PDF[req.offset:req.offset + req.limit])


def _run_reader(monkeypatch, media, serve=_serve_file, shown=None, mid=7):
    """The real reader and client; `_offline` answers in place of Telegram on both connections."""
    log = {"main": None, "second": None}

    import telethon.network as net
    import test_telegram_guard as tg
    real = net.MTProtoSender

    def second_sender(*a, **k):
        s = log["sender"] = real(*a, **k)
        holder = type("C", (), {"_sender": s})()
        log["second"] = tg._offline(holder, _Table(serve))
        return s

    class _Table:
        def __init__(self, serve):
            self.serve = serve

        def get(self, name):
            if name == "GetFileRequest":
                return self._file()
            return {"ImportAuthorizationRequest": types.auth.Authorization(user=types.User(id=1)),
                    "ExportAuthorizationRequest": types.auth.ExportedAuthorization(9, b"exported"),
                    "GetConfigRequest": None, "GetStateRequest": None,
                    "GetHistoryRequest": _page(shown or _post(mid, media))}[name]

        def _file(self):
            n = self.__dict__.setdefault("n", 0)
            self.n = n + 1
            return self.serve(type("R", (), {"offset": n * guard.CHUNK, "limit": guard.CHUNK}))
    monkeypatch.setattr(net, "MTProtoSender", second_sender)

    def factory(creds):
        c = readonly._real_client(creds, reader.channels.values(), files=True)
        c.session.set_dc(HOME_DC, "127.0.0.1", 443)
        log["main"] = _offline(c, _Table(serve))

        async def dc(dc_id, cdn=False):
            return types.DcOption(id=dc_id, ip_address="127.0.0.1", port=443)
        c._get_dc = dc
        return c
    reader = readonly.ChannelFileReader([st.AllowedChannel("chan", 123, 456, "Chan")],
                                        creds_loader=lambda: st.Credentials(1, "0" * 32, ""), client_factory=factory)
    return reader, log


def test_reader_downloads_a_pdf_from_the_home_data_centre(monkeypatch):
    reader, log = _run_reader(monkeypatch, _doc())
    assert reader.fetch("chan", 7) == PDF
    assert log["main"] == ["GetConfigRequest", "GetStateRequest", "GetHistoryRequest", "GetFileRequest", "GetFileRequest"]
    assert log["second"] is None


def test_reader_downloads_from_another_data_centre_over_a_guarded_connection(monkeypatch):
    reader, log = _run_reader(monkeypatch, _doc(dc=4))
    assert reader.fetch("chan", 7) == PDF
    assert log["main"] == ["GetConfigRequest", "GetStateRequest", "GetHistoryRequest", "ExportAuthorizationRequest"]
    assert log["second"] == ["ImportAuthorizationRequest", "GetFileRequest", "GetFileRequest"]

    async def misuse():
        log["sender"]._send_queue.append(RequestState(fn.InvokeWithoutUpdatesRequest(SEND)))
    with pytest.raises(guard.BlockedRequest):
        asyncio.run(misuse())


def test_reader_refuses_wrong_posts_channels_and_incomplete_files(monkeypatch):
    reader, log = _run_reader(monkeypatch, _doc(), shown=_post(6, _doc()))       # post 7 is gone; Telegram shows 6
    assert reader.fetch("chan", 7) is None and "GetFileRequest" not in log["main"]
    reader, log = _run_reader(monkeypatch, _doc(), shown=_post(7, _doc(), chat=999))
    assert reader.fetch("chan", 7) is None and "GetFileRequest" not in log["main"]
    with pytest.raises(PermissionError):
        reader.fetch("someone_else", 7)
    reader, _ = _run_reader(monkeypatch, _doc(), serve=lambda r: types.upload.File(types.storage.FilePdf(), 0, b"short"))
    with pytest.raises(ValueError):
        reader.fetch("chan", 7)
    redirect = types.upload.FileCdnRedirect(5, b"t", b"k", b"i", [])
    reader, _ = _run_reader(monkeypatch, _doc(), serve=lambda r: redirect)
    with pytest.raises(ValueError):
        reader.fetch("chan", 7)


def test_changed_file_request_never_leaves_the_second_connection():
    from telethon.network import MTProtoSender

    async def go():
        c = _client(guard.FILE_REQUESTS, PINNED)
        _, files = _policy(_post(1, _doc(dc=4)))
        s = MTProtoSender(None, loggers=c._log)
        guard._guarded_queue(_second(files), s)
        s._user_connected = True
        for req in (SEND, _history(PEER)):
            with pytest.raises(guard.BlockedRequest):
                s.send(fn.InvokeWithoutUpdatesRequest(req))
        good = RequestState(fn.InvokeWithoutUpdatesRequest(_get(_loc(_doc(dc=4)))))
        changed = RequestState(fn.InvokeWithoutUpdatesRequest(_get(_loc(_doc(dc=4)))))
        s._send_queue.append(changed)
        changed.data = bytes(fn.InvokeWithoutUpdatesRequest(SEND))
        s._send_queue.append(good)
        batch, _ = await s._send_queue.get()
        assert batch == [good]
    asyncio.run(go())


def test_wrapper_gives_files_only_for_pinned_peers():
    w = readonly._FileClient(object(), [PEER])
    for name in ("_c", "read_post_file", "download_media", "session"):
        with pytest.raises(PermissionError):
            getattr(w, name)
    with pytest.raises(PermissionError):
        asyncio.run(w.post_file(types.InputPeerChannel(123, 456), 123, 1))     # equal, but not the pinned object
    with pytest.raises(PermissionError):
        readonly._ReadOnlyClient(object(), [PEER]).post_file


def test_news_fetch_lists_files_without_downloading_them():
    from types import SimpleNamespace as NS
    photo = types.MessageMediaPhoto(photo=types.Photo(1, 2, b"r", WHEN, [types.PhotoSize("x", 800, 600, 90_000)], HOME_DC))
    posts = [NS(id=i, peer_id=NS(channel_id=123), date=WHEN, message=t, media=m)
             for i, t, m in ((3, "Broker note", _doc(name="X\u202e.pdf")), (2, "", photo), (1, "plain", None))]

    class Client:
        async def connect(self): pass
        async def disconnect(self): pass
        async def is_user_authorized(self): return True

        def iter_messages(self, peer, limit, min_id):
            async def gen():
                for p in posts:
                    yield p
            return gen()
    r = readonly.ReadOnlyTelegramReader([st.AllowedChannel("chan", 123, 456, "C")], creds_loader=lambda: None,
                                        client_factory=lambda c: Client(), peer_factory=lambda ch: "p")
    assert [m.message_id for m in r.fetch_new()] == [3, 1]           # the photo has no text of its own
    assert [(f.message_id, f.kind, f.name, f.caption) for f in r.files] == [(3, "pdf", "X.pdf", "Broker note"), (2, "image", "", "")]
