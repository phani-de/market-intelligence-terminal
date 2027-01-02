"""The Today page's counts and the company search behind "+ Add stock"."""
from datetime import datetime, timedelta

import pytest

from mit import db, pipeline, today
from mit.analysis.symbols import SymbolMaster
from mit.models import IST, Item

NOW = datetime(2026, 12, 31, 16, 0, tzinfo=IST)
CSV = """SYMBOL,NAME OF COMPANY, SERIES
INFY,Infosys Limited,EQ
INFOBEAN,InfoBeans Technologies Limited,EQ
OIL,Oil India Limited,EQ
COALINDIA,Coal India Limited,EQ
TITAN,Titan Company Limited,EQ
M&M,Mahindra & Mahindra Limited,EQ
TECHM,Tech Mahindra Limited,EQ
"""


@pytest.fixture
def con(tmp_path):
    return db.open_db(tmp_path / "t.db")


@pytest.fixture
def symbols():
    s = SymbolMaster()
    s.load_equity_csv(CSV)
    return s


def add(con, *stories):
    items = [Item(source="nse", source_id=str(i), time_ist=NOW - timedelta(hours=h), headline=head, symbol=sym)
             for i, (sym, head, h) in enumerate(stories)]
    pipeline.analyse_items(items, SymbolMaster())
    pipeline.score_stories(con, pipeline.store_items(con, items, fetched_at=NOW), now=NOW)


GOOD = "Company bags order worth Rs 1,200 crore"
BAD = "SEBI order: penalty and fraud probe against the company"


def test_empty_database_gives_an_empty_page_without_market_numbers(con):
    t = today.build(con, NOW)
    assert t["brief"] == ["No news stored for the last 24 hours."]
    assert t["top"] == t["my_stocks"] == t["industries"] == [] and t["indices"] == []


def test_my_stocks_show_news_tone_with_bad_news_first(con):
    con.execute("INSERT INTO holdings(symbol) VALUES ('INFY'), ('TCS')")
    con.execute("INSERT INTO watchlists(name) VALUES ('w')")
    con.execute("INSERT INTO watchlist_members VALUES (1,'WIPRO')"); con.commit()
    add(con, ("INFY", GOOD, 1), ("WIPRO", BAD, 2))
    t = today.build(con, NOW)
    assert [(m["symbol"], m["status"]) for m in t["my_stocks"]] == [
        ("WIPRO", "Negative news"), ("INFY", "Positive news"), ("TCS", "No news")]
    assert t["mood"] == {"pos": 1, "neg": 1, "other": 0}
    assert "Negative news on WIPRO." in t["brief"] and "No news on 1 of your 3 stocks." in t["brief"]


def test_a_mixed_story_is_not_called_routine(con):
    con.execute("INSERT INTO holdings(symbol) VALUES ('YESBANK')"); con.commit()
    add(con, ("YESBANK", "Yes Bank Limited has informed the Exchange about Credit Rating", 1))
    story = today.build(con, NOW)["top"][0]
    assert story["sentiment"] == "Mixed" and story["importance"] != "Low"
    assert today.build(con, NOW)["my_stocks"][0]["status"] == "Mixed news"


def test_only_the_last_24_hours_count(con):
    con.execute("INSERT INTO holdings(symbol) VALUES ('INFY')"); con.commit()
    add(con, ("INFY", BAD, 30))
    t = today.build(con, NOW)
    assert t["top"] == [] and t["my_stocks"][0]["status"] == "No news"


def test_search_finds_companies_by_symbol_name_or_later_word(symbols):
    first = lambda q: symbols.search(q)[0]["symbol"]
    assert first("infy") == "INFY" and first("Infosys") == "INFY" and first("m&m") == "M&M"
    assert {"M&M", "TECHM"} <= {r["symbol"] for r in symbols.search("mahindra")}
    assert symbols.search("infosys")[0]["name"] == "Infosys Limited"
    assert symbols.search("zzzz") == [] and symbols.search("  ") == []


def test_everyday_words_do_not_match_a_company(symbols):
    assert symbols.find("Crude oil jumps 6%, coal prices ease") == []
    assert [s for _, s in symbols.find("Oil India and Coal India gain; Titan falls")] == ["OIL", "COALINDIA", "TITAN"]


def test_today_and_search_endpoints(tmp_path):
    from fastapi.testclient import TestClient
    from mit import config
    from mit.ai.provider import NoProvider
    from mit.api import create_app
    from mit.service import Terminal
    s = config.Settings(db_path=tmp_path / "l.db", mock_db_path=tmp_path / "m.db", equity_csv=tmp_path / "list.csv")
    s.equity_csv.write_text(CSV, encoding="utf-8")
    term = Terminal(s, "mock", db.open_db(s.mock_db_path), NoProvider())
    term.cycle()
    c = TestClient(create_app(term), base_url="http://127.0.0.1:8050")
    t = c.get("/api/today").json()
    assert t["top"] and {m["symbol"] for m in t["my_stocks"]} >= {"CUPID", "YESBANK"}
    assert c.get("/api/symbols", params={"q": "infosys"}).json()[0]["symbol"] == "INFY"


def test_my_stocks_tab_keeps_holdings_and_watchlists_apart(tmp_path):
    from fastapi.testclient import TestClient
    from mit import config
    from mit.ai.provider import NoProvider
    from mit.api import create_app
    from mit.service import Terminal
    s = config.Settings(db_path=tmp_path / "l.db", mock_db_path=tmp_path / "m.db", equity_csv=tmp_path / "none.csv")
    term = Terminal(s, "mock", db.open_db(s.mock_db_path), NoProvider())
    term.cycle()
    c = TestClient(create_app(term), base_url="http://127.0.0.1:8050")
    c.post("/api/watchlists", json={"name": "Empty"})
    h = c.get("/api/my-stocks?kind=holding").json()
    w = c.get("/api/my-stocks?kind=watchlist").json()
    assert {x["symbol"] for x in h["stocks"]} == {"CUPID", "YESBANK"}
    assert {x["symbol"] for x in w["stocks"]} == {"HINDCOPPER", "SWIGGY", "DBL", "LAURUSLABS"}
    for d in (h, w):
        own = {x["symbol"] for x in d["stocks"]}
        assert all(s["quote"] is None for s in d["stocks"]) and d["news"] and all(own & set(n["symbols"]) for n in d["news"])
    empty = next(x["id"] for x in w["lists"] if x["name"] == "Empty")
    e = c.get(f"/api/my-stocks?kind=watchlist&watchlist={empty}").json()
    assert e["stocks"] == e["news"] == e["need_to_know"] == []
    assert c.get("/api/my-stocks?kind=other").status_code == 400


def test_need_to_know_puts_bad_news_first_and_flags_rumours(con):
    add(con, ("INFY", GOOD, 1), ("TCS", BAD, 2), ("WIPRO", "Market talk: unconfirmed buzz that Wipro may sell a unit", 1))
    con.execute("UPDATE scores SET reliability='Rumour', priority='P2' WHERE story_id=(SELECT id FROM stories WHERE symbol='WIPRO')")
    con.execute("UPDATE scores SET priority='P1' WHERE story_id IN (SELECT id FROM stories WHERE symbol IN ('INFY','TCS'))")
    status, notes = today.stock_news(con, ["INFY", "TCS", "WIPRO", "ITC"], NOW)
    assert [n["symbol"] for n in notes] == ["TCS", "INFY", "WIPRO"]
    assert "rumour" in notes[2]["why"] and status["ITC"]["status"] == "No news"


def test_look_back_articles_are_not_reported_as_a_price_move(con):
    add(con, ("SWIGGY", "From Laurus Labs' 140% Rally To Swiggy's 48% Crash: The Midcap Winners And Losers Of 2026", 1))
    assert today.stock_news(con, ["SWIGGY"], NOW)[1] == []
