"""Shares at several brokers, BSE-only stocks and their news, and importing lists. All names and figures are made up."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mit import config, db, pipeline, portfolio
from mit.ai.provider import NoProvider
from mit.analysis.symbols import SymbolMaster
from mit.api import create_app
from mit.models import IST, Item
from mit.service import Terminal

LIST = """SYMBOL,NAME OF COMPANY, SERIES, ISIN NUMBER
INFY,Infosys Limited,EQ,INE000A01010
M&M,Mahindra & Mahindra Limited,EQ,INE000B01010
TCS,Tata Consultancy Services Limited,EQ,INE000C01010
"""


@pytest.fixture
def app(tmp_path):
    (tmp_path / "list.csv").write_text(LIST, encoding="utf-8")
    s = config.Settings(db_path=tmp_path / "live.db", mock_db_path=tmp_path / "mock.db", equity_csv=tmp_path / "list.csv")
    term = Terminal(s, "live", db.open_db(s.db_path), NoProvider())
    return term, TestClient(create_app(term), base_url="http://127.0.0.1:8050")


def stock(c, sym, kind="holding"):
    return next(s for s in c.get(f"/api/my-stocks?kind={kind}").json()["stocks"] if s["symbol"] == sym)


def kite(term, sym, qty, avg):
    term.con.execute("INSERT INTO holdings(symbol, source, kite_qty, kite_avg) VALUES (?,'kite',?,?)", (sym, qty, avg)); term.con.commit()


def test_shares_at_two_brokers_are_added_up(app):
    term, c = app
    kite(term, "INFY", 100, 10.0)
    assert c.post("/api/holdings", json={"symbol": "INFY", "broker": "Groww", "quantity": 50, "avg_price": 16}).status_code == 200
    s = stock(c, "INFY")
    assert (s["quantity"], s["avg_price"]) == (150, 12) and [p["broker"] for p in s["parts"]] == ["Zerodha", "Groww"]
    c.post("/api/holdings", json={"symbol": "INFY", "broker": "groww", "quantity": 100, "avg_price": 20})      # same broker: replaced
    assert (stock(c, "INFY")["quantity"], stock(c, "INFY")["avg_price"]) == (200, 15)
    c.post("/api/holdings", json={"symbol": "INFY", "broker": "Dhan", "quantity": 1})
    s = stock(c, "INFY")
    assert s["quantity"] == 201 and s["avg_price"] is None and s["no_average"] == ["Dhan"] and s["gain"] is None
    assert c.delete("/api/holdings/INFY/brokers/Dhan").status_code == 200 and stock(c, "INFY")["avg_price"] == 15


def test_shares_typed_without_a_broker_are_never_counted_twice(app):
    term, c = app
    c.post("/api/holdings", json={"symbol": "INFY", "quantity": 7, "avg_price": 9})
    assert stock(c, "INFY")["quantity"] == 7 and stock(c, "INFY")["typed_counted"]
    term.con.execute("UPDATE holdings SET kite_qty=7, kite_avg=9"); term.con.commit()
    s = stock(c, "INFY")
    assert s["quantity"] == 7 and not s["typed_counted"] and s["typed"] == 7


def test_broker_entries_need_a_name_and_a_quantity(app):
    _, c = app
    for bad in ({"broker": "Groww"}, {"broker": "Groww", "quantity": 0}, {"broker": "Zerodha", "quantity": 1}, {"broker": "<b>", "quantity": 1}):
        assert c.post("/api/holdings", json={"symbol": "INFY"} | bad).status_code == 400
    assert c.get("/api/holdings").json() == []


def test_removing_the_last_broker_removes_the_stock_unless_it_has_a_note(app):
    term, c = app
    for sym, note in (("INFY", ""), ("TCS", "long term")):
        c.post("/api/holdings", json={"symbol": sym, "broker": "Groww", "quantity": 1, "notes": note})
        c.delete(f"/api/holdings/{sym}/brokers/Groww")
    assert [h["symbol"] for h in c.get("/api/holdings").json()] == ["TCS"]
    c.post("/api/holdings", json={"symbol": "TCS", "broker": "Groww", "quantity": 1})
    c.delete("/api/holdings/TCS")
    assert term.con.execute("SELECT COUNT(*) FROM broker_holdings").fetchone()[0] == 0


def test_selling_at_zerodha_keeps_shares_held_elsewhere(app):
    from mit.kite.feed import KiteFeed
    from mit.kite.mock import MockKite
    term, c = app
    now = datetime(2026, 12, 30, 11, 0, tzinfo=IST)
    kite(term, "INFY", 10, 5.0); kite(term, "TCS", 10, 5.0)
    portfolio.set_broker(term.con, "INFY", "Groww", 4, 6)
    f = KiteFeed(term.con, {}, client=MockKite(lambda: now))
    f.tick(now); f.tick(now + timedelta(hours=7))
    assert [h["symbol"] for h in c.get("/api/holdings").json()] == ["INFY"] and stock(c, "INFY")["quantity"] == 4


# ---------------------------------------------------------------- reading a broker's list
FILE = """Holdings statement,,,,
Client ID,XX0000,,,
,,,,
Stock Name,ISIN,Quantity,Average buy price,Closing value
Infosys Ltd,INE000A01010,"1,000","₹1,234.50",1
Mahindra & Mahindra,INE000B01010,5,100,1
Small Bse Works Limited,INE999Z01010,20,10,1
Infosys Ltd,INE000A01010,1000,1000,1
Broken Co,,,5,
Total,,1025,,
"""


def preview(c, text, kind="holding", **k):
    r = c.post("/api/import/preview", json={"kind": kind, "text": text} | k)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_broker_file_is_read_below_its_titles(app):
    _, c = app
    d = preview(c, FILE)
    assert d["header"][0] == "Stock Name" and d["columns"] == {"isin": 1, "name": 0, "quantity": 2, "avg": 3}
    rows = {r["said"]: r for r in d["rows"]}
    assert (rows["Infosys Ltd"]["symbol"], rows["Infosys Ltd"]["quantity"], rows["Infosys Ltd"]["avg_price"]) == ("INFY", 2000, 1117.25)
    assert rows["Mahindra & Mahindra"]["symbol"] == "M&M"
    assert rows["Small Bse Works Limited"]["how"] == "" and rows["Broken Co"]["how"] == "no quantity" and "Total" not in rows
    assert c.get("/api/holdings").json() == []                     # a preview saves nothing


@pytest.mark.parametrize("header, want", [
    ("Symbol,ISIN,Sector,Quantity Available,Quantity Discrepant,Quantity Long Term,Average Price,Previous Closing Price", {"symbol": 0, "isin": 1, "quantity": 3, "avg": 6}),
    ("Instrument,Qty.,Avg. cost,LTP,Cur. val", {"symbol": 0, "quantity": 1, "avg": 2}),
    ("Scrip Name,Net Qty,Avg Buy Price,LTP", {"name": 0, "quantity": 1, "avg": 2}),
    ("Company Name,ISIN Code,Total Quantity,Average Cost Price", {"name": 0, "quantity": 2, "avg": 3})])
def test_common_headers(header, want):
    got = portfolio.guess_columns(header.split(","))
    assert {k: got.get(k) for k in want} == want


def test_columns_can_be_chosen_and_pasted_cells_work(app):
    _, c = app
    text = "A\tB\tC\nINFY-EQ\t12\t90.5\nNSE:TCS\t3\t"
    assert preview(c, text)["problem"]
    d = preview(c, text, columns={"symbol": 0, "quantity": 1, "avg": 2, "name": 99})
    assert [(r["symbol"], r["quantity"], r["avg_price"]) for r in d["rows"]] == [("INFY", 12, 90.5), ("TCS", 3, None)]


def test_a_symbol_with_another_companys_isin_is_not_matched(app):
    _, c = app
    d = preview(c, "Symbol,ISIN,Qty\nINFY,INE999Z01010,5")
    assert d["rows"][0]["symbol"] == ""


def test_a_list_saves_quietly_and_a_complete_one_removes_sold_stocks(app):
    term, c = app
    term.con.execute("INSERT INTO news_items(uid, source, source_id, published_at, fetched_at, headline, content_hash) VALUES ('x','s','1','t','t','h','c')")
    save = lambda rows, **k: c.post("/api/import/save", json={"broker": "Groww", "rows": rows} | k)
    assert save([{"symbol": "INFY", "quantity": 5, "avg_price": 10}, {"symbol": "TCS", "quantity": 1}]).json() == {"saved": 2, "removed": 0}
    assert save([{"symbol": "INFY", "quantity": 6}]).json()["removed"] == 0 and stock(c, "TCS")
    assert save([{"symbol": "INFY", "quantity": 6}], replace=True).json()["removed"] == 1
    assert [h["symbol"] for h in c.get("/api/holdings").json()] == ["INFY"]
    for bad in ([{"symbol": "INFY"}], [{"symbol": "INFY", "quantity": -1}], [{"symbol": "INFY", "quantity": 1}] * 2, [{"symbol": "<x>", "quantity": 1}], []):
        assert save(bad).status_code in (400, 422)
    log = str([tuple(r) for r in term.con.execute("SELECT action, detail FROM audit_log")])
    assert "INFY" not in log and "Groww" not in log
    assert c.post("/api/import/save", json={"rows": []}, headers={"Origin": "http://evil.example"}).status_code == 403


def test_a_watchlist_can_be_pasted(app):
    _, c = app
    c.post("/api/watchlists", json={"name": "W"})
    d = preview(c, "INFY, tcs; Mahindra & Mahindra\nBSE:SMALLBSE\nSome Unknown Company Name Here\nINFY", "watchlist")
    assert [(r["symbol"], r["how"]) for r in d["rows"]] == [("INFY", "matched"), ("TCS", "matched"), ("M&M", "matched"), ("SMALLBSE", "outside"), ("", "")]
    assert c.post("/api/import/save", json={"watchlist": 1, "rows": [{"symbol": r["symbol"]} for r in d["rows"] if r["symbol"]]}).json()["saved"] == 4
    assert stock(c, "SMALLBSE", "watchlist")["needs_name"] and not stock(c, "INFY", "watchlist")["needs_name"]
    assert c.post("/api/import/save", json={"watchlist": 9, "rows": [{"symbol": "INFY"}]}).status_code == 404


# ---------------------------------------------------------------- news on stocks outside NSE's list
def post_news(term, head):
    now = datetime.now(IST)
    items = [Item(source="telegram:chan", source_id=str(abs(hash(head))), time_ist=now - timedelta(minutes=5), headline=head, text=head)]
    pipeline.analyse_items(items, term.symbols)
    pipeline.score_stories(term.con, pipeline.store_items(term.con, items, fetched_at=now), now=now)


def test_a_named_bse_stock_gets_its_old_and_new_telegram_news(app):
    term, c = app
    post_news(term, "Small Bse Works bags order worth Rs 900 crore")
    kite(term, "SMALLBSE", 10, 5.0)
    portfolio.note_extra(term.con, "SMALLBSE", "BSE:SMALLBSE")
    s = stock(c, "SMALLBSE")
    assert s["exchange"] == "BSE" and s["needs_name"] and s["count"] == 0
    alerts = term.con.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    assert c.post("/api/stocks/SMALLBSE/name", json={"name": "Small Bse Works Limited"}).status_code == 200
    assert term.con.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == alerts                # older news raises none
    assert stock(c, "SMALLBSE")["count"] == 1 and not stock(c, "SMALLBSE")["needs_name"]
    post_news(term, "SMALL BSE WORKS: SEBI PENALTY AND FRAUD PROBE AGAINST THE COMPANY")
    assert term.con.execute("SELECT priority FROM alerts ORDER BY id DESC").fetchone()[0] == "P1"
    c.post("/api/stocks/SMALLBSE/name", json={"name": "Other Name Industries"})                   # corrected: the old name is dropped
    assert term.symbols.lookup("Small Bse Works") == "" and term.symbols.lookup("Other Name Industries") == "SMALLBSE"
    assert c.post("/api/stocks/INFY/name", json={"name": "Wrong"}).status_code == 400
    again = Terminal(term.s, "live", term.con, NoProvider())
    assert again.symbols.lookup("Other Name Industries") == "SMALLBSE"


def test_naming_a_stock_never_changes_tables_in_use():
    s = SymbolMaster()
    before, size = s.name_to_symbol, len(s.name_to_symbol)
    s.name_stock("SMALLBSE", "Small Bse Works Limited")
    assert len(before) == size and s.name_to_symbol is not before and s.find("News: Small Bse Works wins")[0][1] == "SMALLBSE"
    assert s.find_all("A note on Small Bse Works today")[0][2] == "SMALLBSE"
