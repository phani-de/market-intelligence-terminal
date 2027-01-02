"""The Zerodha Kite connection can read prices, history and holdings, and can send nothing else.

Made-up keys, prices and holdings only. Nothing here reaches the network (see conftest.py).
"""
import ast
import io
import json
import threading
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from mit import config, db, portfolio
from mit.ai.provider import NoProvider
from mit.api import create_app
from mit.kite import client, connect, guard, prices, store
from mit.kite.feed import GONE, KiteFeed, isin_map
from mit.kite.mock import MockKite
from mit.models import IST
from mit.service import Terminal

PKG = Path(__file__).resolve().parent.parent / "mit"
NOW = datetime(2026, 12, 30, 11, 0, tzinfo=IST)          # a Wednesday, market open
WIRE: list[bytes] = []


class Sock:
    answer = b'{"status":"success","data":[]}'
    status = "200 OK"

    def sendall(self, data): WIRE.append(data)
    def makefile(self, *a, **k): return io.BytesIO(f"HTTP/1.1 {self.status}\r\nContent-Length: {len(self.answer)}\r\n\r\n".encode() + self.answer)
    def close(self): pass


def offline(cls, sock=Sock):
    class C(cls):
        def connect(self): self.sock = sock()
    return C


READ, LOGIN = offline(guard.ReadConnection), offline(guard.LoginConnection)


@pytest.fixture(autouse=True)
def clean_wire():
    WIRE.clear()


# ---------------------------------------------------------------- nothing but reading leaves the computer
FORBIDDEN = ["/orders/regular", "/orders/amo", "/orders", "/trades", "/gtt/triggers", "/gtt/triggers/1", "/alerts", "/user/margins",
             "/user/margins/equity", "/user/profile", "/margins/orders", "/margins/basket", "/charges/orders", "/portfolio/positions",
             "/portfolio/holdings/authorise", "/portfolio/holdings/auctions", "/mf/orders", "/mf/sips", "/mf/holdings", "/session/token",
             "/session/refresh_token", "/instruments", "/", ""]


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
def test_every_other_kite_request_is_refused(method):
    for target in FORBIDDEN + (["/portfolio/holdings", "/quote?i=NSE:INFY"] if method != "GET" else []):
        for body in (None, b"tradingsymbol=INFY&transaction_type=BUY&quantity=1"):
            with pytest.raises((guard.Refused, ValueError)):
                READ().request(method, target, body=body, headers={"Authorization": "token a:b"})
    assert WIRE == []


@pytest.mark.parametrize("target", [
    "/portfolio/holdings/", "/portfolio/holdings?x=1", "/portfolio/holdings/../../orders/regular", "//orders/regular", "/quote", "/quote?i=NFO:X",
    "/quote?i=BSE:ABC&method=POST", "/quote?i=BSE:%2e%2e", "/quote?i=BFO:SENSEX", "/quote?i=BSE:ABC&i=NFO:X", "/quote?i=XBSE:ABC", "/quote?i=NSE:INFY&method=POST", "/quote?i=NSE:INFY#/orders", "/quote?i=NSE:%2e%2e", "/quote/ltp?i=NSE:INFY",
    "https://api.kite.trade/orders/regular", "https://example.com/quote?i=NSE:INFY", "/Portfolio/Holdings",
    "/instruments/historical/1/day?from=2026-01-01%2000:00:00&to=2026-01-02%2000:00:00&oi=1", "/instruments/historical/x/day"])
def test_near_misses_are_refused(target):
    with pytest.raises(guard.Refused):
        READ().request("GET", target)
    assert WIRE == []


def test_bytes_sent_around_the_client_are_checked_too():
    ok = b"GET /portfolio/holdings HTTP/1.1\r\nHost: api.kite.trade\r\n\r\n"
    order = b"POST /orders/regular HTTP/1.1\r\nHost: api.kite.trade\r\n\r\n"
    bad = [order, ok + order, ok + b"x=1", ok[:-2], b"", bytearray(ok), io.BytesIO(order), [order],
           ok.replace(b"Host: api.kite.trade", b"Host: example.com"),
           ok.replace(b"\r\n\r\n", b"\r\nX-HTTP-Method-Override: POST\r\n\r\n"),
           ok.replace(b"\r\n\r\n", b"\r\nContent-Length: 5\r\n\r\n"),
           ok.replace(b"\r\n\r\n", b"\nPOST /orders/regular HTTP/1.1\r\n\r\n"),
           ok.replace(b"\r\n\r\n", b"\r\nhost: api.kite.trade\r\n\r\n")]
    for data in bad:
        with pytest.raises(guard.Refused):
            READ().send(data)
    assert WIRE == []
    READ().send(ok)
    assert WIRE == [ok]


def test_connection_cannot_be_pointed_elsewhere_or_through_a_proxy():
    c = guard.ReadConnection()
    with pytest.raises(guard.Refused):
        c.set_tunnel("example.com")
    for name, value in (("host", "example.com"), ("port", 80), ("_tunnel_host", "example.com")):
        c = guard.ReadConnection()
        setattr(c, name, value)
        with pytest.raises(guard.Refused):
            c.connect()
    import ssl
    assert c._context.verify_mode == ssl.CERT_REQUIRED and c._context.check_hostname


def test_base_connection_can_send_nothing():
    with pytest.raises(guard.Refused):
        offline(guard._Guarded)().request("GET", "/portfolio/holdings")


def test_login_connection_sends_only_the_last_login_step():
    body = b"api_key=abcdef&request_token=abcdef&checksum=" + b"0" * 64
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    for method, target, data in (("GET", "/portfolio/holdings", None), ("POST", "/orders/regular", body), ("DELETE", "/session/token", None),
                                 ("PUT", "/session/token", body)):
        with pytest.raises(guard.Refused):
            LOGIN().request(method, target, body=data, headers=form)
    assert WIRE == []
    with pytest.raises(guard.Refused):
        LOGIN().request("POST", "/session/token", body=b"tradingsymbol=INFY&quantity=1", headers=form)
    assert all(b"tradingsymbol" not in w for w in WIRE)
    WIRE.clear()
    LOGIN().request("POST", "/session/token", body=body, headers=form)
    assert WIRE[0].startswith(b"POST /session/token HTTP/1.1\r\n") and WIRE[1] == body


def test_everything_the_client_asks_for_is_allowed():
    k = client.KiteClient("abcdef", "tokentoken", connect=READ, sleep=lambda s: None)
    k.holdings()

    class Empty(Sock):
        answer = b'{"status":"success","data":{}}'
    k._connect = offline(guard.ReadConnection, Empty)
    k.quotes(["M&M", "BAJAJ-AUTO", "NIFTY 50"] + [f"S{i}" for i in range(250)])
    k.candles(408065, "minute", NOW - timedelta(hours=1), NOW)
    k.candles(408065, "day", NOW - timedelta(days=400), NOW)
    lines = [w.split(b"\r\n")[0] for w in WIRE]
    assert len(lines) == 5 and all(x.startswith(b"GET ") for x in lines)
    assert b"NSE:M%26M&i=NSE:BAJAJ-AUTO&i=NSE:NIFTY%2050" in lines[1]


def test_only_the_guard_can_reach_zerodha():
    """No other file may open its own connection to Kite, name an order address, or change the guard."""
    for py in PKG.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        if py.name != "guard.py":
            assert "api.kite.trade" not in text, py
            assert "READ_TARGET" not in text and "LOGIN_TARGET" not in text, py
        if py.parent.name == "kite":
            names = {a.name for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Import) for a in n.names} | \
                    {n.module for n in ast.walk(ast.parse(text)) if isinstance(n, ast.ImportFrom) and n.module}
            net = {"requests", "httpx", "curl_cffi", "socket", "urllib.request", "urllib3", "aiohttp", "http.client", "kiteconnect"}
            assert not names & (net - ({"http.client"} if py.name == "guard.py" else set())), py
    for f in ("requirements.txt", "requirements-dev.txt"):
        assert "kiteconnect" not in (PKG.parent / f).read_text(encoding="utf-8")


# ---------------------------------------------------------------- keys and login
def test_secrets_are_hidden_encrypted_and_outside_the_repository():
    store.save_app(store.App("keykeykey", "verysecretvalue"))
    store.save_session(store.Session("keykeykey", "accesstokenvalue", NOW))
    assert "secret" not in repr(store.load_app()) and "accesstoken" not in repr(store.load_session())
    assert "accesstoken" not in repr(client.KiteClient("keykeykey", "accesstokenvalue"))
    assert store.load_app().api_secret == "verysecretvalue"
    import sys
    if sys.platform == "win32":
        for name in (store.APP, store.SESSION):
            raw = (store.box.home() / name).read_bytes()
            assert b"verysecret" not in raw and b"accesstoken" not in raw and b"keykeykey" not in raw
    assert store.forget() and store.load_app() is None and store.load_session() is None
    ignored = (PKG.parent / ".gitignore").read_text(encoding="utf-8")
    assert "*.dpapi" in ignored and "kite_app*" in ignored and "kite_session*" in ignored


def test_session_ends_at_six_the_next_morning():
    end = lambda h: store.Session("a", "b", NOW.replace(hour=h)).ends
    assert end(8) == datetime(2026, 12, 31, 6, 0, tzinfo=IST) and end(5) == datetime(2026, 12, 30, 6, 0, tzinfo=IST)


def get(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5) as r:
            return r.status
    except HTTPError as e:
        return e.code


def test_login_page_accepts_only_the_answer_it_is_waiting_for(capsys):
    url, tried = "http://127.0.0.1:18077/kite", []
    good = "?status=success&request_token=onetimetoken&state="

    def visits():
        for bad in (good + "wrong", "?request_token=onetimetoken&status=success", good.replace("onetimetoken", "a%20b") + "right"):
            tried.append(get(url + bad))
        tried.append(get(url.replace("/kite", "/other") + good + "right"))
        tried.append(get(url + good + "right"))
    got = connect.wait_for_login("right", lambda: threading.Thread(target=visits).start(), port=18077, seconds=20)
    assert got == "onetimetoken" and tried[:4] == [400] * 4
    out = capsys.readouterr()
    assert "onetimetoken" not in out.out + out.err
    q = parse_qs(urlsplit(connect.login_url("abcdef", "xyz")).query)
    assert q == {"v": ["3"], "api_key": ["abcdef"], "redirect_params": ["state=xyz"]}


def test_full_login_prints_no_secret_and_saves_a_session(monkeypatch, capsys):
    typed = iter(["keykeykey", "verysecretvalue"])
    monkeypatch.setattr(connect.getpass, "getpass", lambda *_: next(typed))
    monkeypatch.setattr(connect, "wait_for_login", lambda *a, **k: "onetimetoken")

    class Answer(Sock):
        answer = json.dumps({"status": "success", "data": {"access_token": "accesstokenvalue"}}).encode()
    monkeypatch.setattr(connect, "exchange", lambda *a: client.exchange(*a, connect=offline(guard.LoginConnection, Answer)))
    connect.main(["setup"]); connect.main(["login"]); connect.main(["status"])
    out = capsys.readouterr().out
    assert store.load_session().access_token == "accesstokenvalue" and "Logged in until 6 AM" in out
    assert not any(x in out for x in ("keykeykey", "verysecret", "onetimetoken", "accesstoken"))
    assert b"verysecret" not in b"".join(WIRE)           # only its checksum is sent


@pytest.mark.parametrize("status,body,kind", [
    ("403 Forbidden", {"status": "error", "error_type": "TokenException"}, "login"), ("403 Forbidden", {"error_type": "PermissionException"}, "plan"),
    ("429 Too Many", {}, "busy"), ("502 Bad", "<html>", "network"), ("400 Bad", {"error_type": "InputException"}, "answer"), ("200 OK", [1], "answer"),
    ("302 Found", {}, "answer")])
def test_errors_are_understood(status, body, kind):
    class Bad(Sock):
        answer = json.dumps(body).encode()
    Bad.status = status
    with pytest.raises(client.KiteError) as e:
        client.KiteClient("abcdef", "tokentoken", connect=offline(guard.ReadConnection, Bad), sleep=lambda s: None).holdings()
    assert e.value.kind == kind and "tokentoken" not in str(e.value)


# ---------------------------------------------------------------- price arithmetic
def last(price=110.0, prev=100.0, at=NOW, **k):
    return {"price": price, "prev_close": prev, "volume": 1000, "traded_at": at.isoformat(), "m15": None, "h1": None, "is_mock": 0} | k


def history(closes, end=NOW, volume=1000):
    days, d = [], end
    for c in reversed(closes):
        d -= timedelta(days=1)
        while d.weekday() > 4:
            d -= timedelta(days=1)
        days.append({"day": d.date().isoformat(), "high": c, "low": c, "close": c, "volume": volume})
    return days[::-1]


def test_moves_use_the_right_earlier_price():
    days = [{"day": d, "high": c, "low": c, "close": c, "volume": 1} for d, c in
            [("2026-11-27", 50), ("2026-11-30", 55), ("2026-12-01", 60), ("2026-12-23", 80), ("2026-12-24", 88), ("2026-12-29", 100), ("2026-12-30", 1)]]
    m = prices.describe(last(), days)["moves"]
    assert m == {"15 min": None, "1 hour": None, "1 day": 10.0, "1 week": 37.5, "1 month": 100.0}


def test_short_moves_stay_inside_one_session():
    c = [(NOW.replace(hour=9, minute=15) + timedelta(minutes=i), 100 + i, 0, 0, 101 + i, 1) for i in range(106)]      # 9:15 to 11:00
    assert prices.move_since(c, 220.5, NOW, 60) == pytest.approx((220.5 / 145 - 1) * 100, abs=.01)
    assert prices.move_since(c, 110, NOW.replace(hour=9, minute=25), 15) is None
    assert prices.move_since(c, 110, NOW + timedelta(days=1), 15) is None and prices.move_since([], 110, NOW, 15) is None
    assert prices.session_end(NOW, NOW.replace(hour=20)).hour == 15
    assert prices.session_end(NOW, NOW + timedelta(days=3)) == NOW.replace(hour=15, minute=30)


def test_before_the_open_yesterdays_own_move_is_kept():
    assert prices.describe(last(110, 110), history([90, 100]))["moves"]["1 day"] == 10.0
    assert prices.describe(last(110, None), [])["moves"]["1 day"] is None


def test_a_split_is_not_shown_as_a_crash():
    d = prices.describe(last(51, 50), history([100] * 250 + [50] * 3))
    assert d["moves"]["1 day"] == 2.0 and d["moves"]["1 month"] is None and "New 1-year low" not in d["labels"] and d["note"]
    fresh = prices.describe(last(51, 50), history([100] * 250))          # split today: history not adjusted yet
    assert fresh["moves"]["1 week"] is None and fresh["labels"] == [] and fresh["note"]


def test_labels_need_enough_history_and_say_what_happened():
    assert prices.describe(last(), history([100] * 10))["labels"] == []
    up = prices.describe(last(130, 120, volume=3000), history([100 + i * .1 for i in range(250)]))["labels"]
    assert up == ["New 1-year high", "Volume 3.0× usual", "Above 50- and 200-day averages"]
    assert prices.describe(last(90, 95), history([100] * 30))["labels"] == ["Below its 20-day low"]


# ---------------------------------------------------------------- the running feed
@pytest.fixture
def con(tmp_path):
    return db.open_db(tmp_path / "t.db")


def holding(symbol="AAA", qty=10, avg=100.0, **k):
    return {"tradingsymbol": symbol, "exchange": "NSE", "isin": "", "quantity": qty, "t1_quantity": 0, "average_price": avg} | k


def feed(con, *held, isin=None):
    k = MockKite(lambda: NOW, list(held))
    return KiteFeed(con, isin or {}, client=k), k


def own(con):
    return {r["symbol"]: dict(r) for r in con.execute("SELECT * FROM holdings")}


def test_holdings_are_added_without_touching_what_was_typed(con):
    con.execute("INSERT INTO holdings(symbol, quantity, avg_price, notes) VALUES ('AAA', 5, 50, 'long term')"); con.commit()
    f, k = feed(con, holding(qty=8, t1_quantity=2), holding("BBB-BE"), holding("CCC", exchange="BSE"), holding("ODD", exchange="BSE", isin="X1"),
                holding("ZERO", qty=0), holding("PLG", qty=0, collateral_quantity=7), isin={"X1": "DDD"})
    f.tick(NOW)
    h = own(con)
    assert set(h) == {"AAA", "BBB", "CCC", "DDD", "PLG"} and f.skipped == 0
    assert (h["AAA"]["quantity"], h["AAA"]["avg_price"], h["AAA"]["notes"], h["AAA"]["source"], h["AAA"]["kite_qty"]) == (5, 50, "long term", "manual", 10)
    assert h["BBB"]["source"] == "kite" and "7 more pledged" in h["PLG"]["kite_note"]
    k._held = [holding(qty=4)]
    f.tick(NOW + timedelta(hours=7))
    assert set(own(con)) == {"AAA", "BBB", "CCC", "DDD", "PLG"}          # missing once: kept
    f.tick(NOW + timedelta(hours=14))
    assert set(own(con)) == {"AAA"}                                      # missing twice: sold
    k._held = []
    f.tick(NOW + timedelta(hours=21)); f.tick(NOW + timedelta(hours=28))
    a = own(con)["AAA"]                                                  # typed by the owner: never deleted
    assert a["quantity"] == 5 and a["kite_qty"] is None and a["kite_note"] == GONE
    assert not any(x in str([tuple(r) for r in con.execute("SELECT detail FROM audit_log")]) for x in ("AAA", "100", "BBB"))


def test_same_stock_on_both_exchanges_is_combined(con):
    f, _ = feed(con, holding(qty=10, avg=100.0, isin="X"), holding("A1", qty=30, avg=200.0, exchange="BSE", isin="X"), isin={"X": "AAA"})
    f.tick(NOW)
    assert (own(con)["AAA"]["kite_qty"], own(con)["AAA"]["kite_avg"]) == (40, 175)


def test_bse_stocks_are_kept_apart_and_priced_from_bse(con):
    """A BSE code can be another company's NSE symbol, so it is never mixed up with it."""
    con.execute("INSERT INTO holdings(symbol) VALUES ('TYPED')"); con.commit()
    f, k = feed(con, holding("ONLYBSE", exchange="BSE", isin="Y1"), holding("AAA", qty=3, exchange="BSE", isin="Y2"),
                holding("AAA", qty=5, isin="X"), holding("a b", exchange="BSE"), isin={"X": "AAA"})
    asked, real = [], k.quotes
    k.quotes = lambda names: asked.extend(names) or {n: q for n, q in real(names).items() if n in ("BSE:TYPED", "BSE:ONLYBSE", "BSE:AAA", "AAA")}
    f.tick(NOW)
    h = own(con)
    assert set(h) == {"TYPED", "ONLYBSE", "AAA", "AAA-BSE"} and f.skipped == 1
    assert (h["AAA"]["kite_qty"], h["AAA-BSE"]["kite_qty"]) == (5, 3) and "ONLYBSE" not in asked
    assert set(prices.for_symbols(con, list(h))) == set(h)
    assert {s: x["kite_name"] for s, x in portfolio.extras(con).items()} == {"ONLYBSE": "BSE:ONLYBSE", "AAA-BSE": "BSE:AAA", "TYPED": "BSE:TYPED"}
    again, k2 = feed(con)
    asked2, real2 = [], k2.quotes
    k2.quotes = lambda names: asked2.extend(names) or real2(names)
    again._hold_next = NOW + timedelta(hours=1)
    again.tick(NOW)
    assert "BSE:TYPED" in asked2 and "TYPED" not in asked2                # remembered after a restart


def test_bse_names_go_out_as_bse():
    class Empty(Sock):
        answer = b'{"status":"success","data":{"BSE:M&M":{"last_price":1}}}'
    k = client.KiteClient("abcdef", "tokentoken", connect=offline(guard.ReadConnection, Empty), sleep=lambda s: None)
    assert k.quotes(["BSE:M&M", "INFY"]) == {"BSE:M&M": {"last_price": 1}}
    assert b"GET /quote?i=BSE:M%26M&i=NSE:INFY HTTP/1.1" in WIRE[0]


def test_import_raises_no_alerts(con, monkeypatch):
    from mit import pipeline
    seen = []
    monkeypatch.setattr(pipeline, "rescore_all", lambda con, **k: seen.append(k))
    feed(con, holding())[0].tick(NOW)
    assert seen == [{"quiet": True}]


def test_prices_moves_and_history_fill_in(con):
    f, _ = feed(con, holding())
    assert f.tick(NOW) and f.status()["state"] == "on"
    q = prices.for_symbols(con, ["AAA"])["AAA"]
    assert all(v is not None for v in q["moves"].values())
    assert [x["name"] for x in prices.indices(con)] == prices.INDICES
    assert con.execute("SELECT MAX(day) FROM price_days WHERE symbol='AAA'").fetchone()[0] < NOW.date().isoformat()
    assert not f.tick(NOW + timedelta(seconds=20))                       # nothing due yet


def test_stock_without_trades_shows_nothing(con):
    f, k = feed(con, holding())
    real = k.quotes
    k.quotes = lambda names: {n: q | {"last_price": 0, "last_trade_time": "0001-01-01 00:00:00"} for n, q in real(names).items()}
    f.tick(NOW)
    assert prices.for_symbols(con, ["AAA"]) == {} and prices.indices(con) == []


def test_after_zerodha_ends_the_session_the_app_stops_asking(con, monkeypatch):
    f = KiteFeed(con, {})
    assert not f.tick(NOW) and f.status()["state"] == "off"
    asked = []

    class Ended:
        def __init__(self, *a): pass
        def holdings(self): asked.append(1); raise client.KiteError("login", "Zerodha ended the session")
    monkeypatch.setattr("mit.kite.feed.KiteClient", Ended)
    store.save_app(store.App("keykeykey", "verysecretvalue"))
    store.save_session(store.Session("keykeykey", "accesstokenvalue", NOW))
    for i in range(5):
        f.tick(NOW + timedelta(minutes=i))
    assert asked == [1] and f.status()["state"] == "login"
    store.save_session(store.Session("keykeykey", "accesstokenvalue2", NOW))
    f._mark = -1                                                         # the file changed
    f.tick(NOW)
    assert asked == [1, 1]
    f._mark = -1
    f.tick(NOW + timedelta(days=1))                                      # past 6 AM: not even one request
    assert asked == [1, 1] and f.status()["state"] == "login"


def test_slow_down_is_respected(con):
    f, k = feed(con)
    n = []
    def busy(): n.append(1); raise client.KiteError("busy", "slow down")
    k.holdings = busy
    f.tick(NOW); f.tick(NOW + timedelta(minutes=5))
    assert n == [1] and f.status()["state"] == "problem"


def test_isin_map_reads_nse_list(tmp_path):
    p = tmp_path / "e.csv"
    p.write_text("SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\nAAA,A Ltd,EQ,x,5,1,INE000X01010,5\n")
    assert isin_map(p) == {"INE000X01010": "AAA"} and isin_map(tmp_path / "none.csv") == {}


# ---------------------------------------------------------------- dashboard
def app(tmp_path, mode):
    s = config.Settings(db_path=tmp_path / "live.db", mock_db_path=tmp_path / "mock.db", equity_csv=tmp_path / "none.csv", use_bse=False,
                        telegram_account_enabled=False)
    term = Terminal(s, mode, db.open_db(s.mock_db_path if mode == "mock" else s.db_path), NoProvider())
    return term, TestClient(create_app(term), base_url="http://127.0.0.1:8050")


def test_mock_prices_are_flagged_and_live_has_none_before_login(tmp_path):
    term, c = app(tmp_path, "mock")
    term.cycle(); term.price_tick()
    d = c.get("/api/my-stocks?kind=holding").json()
    assert d["kite"]["is_mock"] and d["stocks"] and all(s["quote"]["is_mock"] for s in d["stocks"])
    assert all(x["is_mock"] for x in c.get("/api/today").json()["indices"])
    term, c = app(tmp_path, "live")
    term.price_tick()
    c.post("/api/holdings", json={"symbol": "AAA", "quantity": 1})
    d = c.get("/api/my-stocks?kind=holding").json()
    assert d["kite"]["state"] == "off" and d["stocks"][0]["quote"] is None and c.get("/api/indices").json() == []


def test_dashboard_shows_zerodha_figures_and_keeps_edits(tmp_path):
    term, c = app(tmp_path, "live")
    term.kite, _ = feed(term.con, holding(qty=10, avg=100.0))
    term.kite.tick(NOW)
    row = lambda: c.get("/api/my-stocks?kind=holding").json()["stocks"][0]
    assert (row()["quantity"], row()["avg_price"], row()["source"], row()["from_kite"]) == (10, 100, "kite", 1)
    c.post("/api/holdings", json={"symbol": "AAA", "notes": "why I own it"})
    assert row()["source"] == "kite" and row()["notes"] == "why I own it"
    c.post("/api/holdings", json={"symbol": "AAA", "quantity": 3})
    assert row()["source"] == "manual" and row()["quantity"] == 10 and row()["typed"] == 3


def test_no_api_path_reaches_kite_or_shows_keys(tmp_path):
    term, c = app(tmp_path, "live")
    store.save_app(store.App("keykeykey", "verysecretvalue"))
    assert not [r.path for r in c.app.routes if "kite" in getattr(r, "path", "") or "order" in getattr(r, "path", "")]
    for path in ("/api/status", "/api/my-stocks?kind=holding", "/api/audit", "/api/sources"):
        assert "keykeykey" not in c.get(path).text and "verysecret" not in c.get(path).text
