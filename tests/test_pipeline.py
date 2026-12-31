"""Ingestion, story grouping, P1-P4 priority, sentiment and reliability on mock data."""
from datetime import datetime, timedelta

import pytest

from mit import db, pipeline
from mit.analysis.symbols import SymbolMaster
from mit.intel import scoring
from mit.models import IST, Item


@pytest.fixture
def con(tmp_path):
    return db.open_db(tmp_path / "t.db")


def item(source, sid, headline, text="", symbol="", minutes=0, mock=True):
    return Item(source=source, source_id=str(sid), time_ist=datetime(2026, 12, 31, 10, 0, tzinfo=IST) + timedelta(minutes=minutes),
                headline=headline, text=text, symbol=symbol, extra={"is_mock": mock})


NOW = datetime(2026, 12, 31, 10, 30, tzinfo=IST)


def run(con, items):
    pipeline.analyse_items(items, SymbolMaster())
    sids = pipeline.store_items(con, items, fetched_at=NOW)
    return sids, pipeline.score_stories(con, sids, now=NOW)


def test_holding_news_is_p1_and_alerts_once(con):
    con.execute("INSERT INTO holdings(symbol) VALUES ('YESBANK')"); con.commit()
    a = item("telegram:share_market_news_livee", 1, "YES BANK: SMBC TO BUY 24.99% STAKE, OPEN OFFER WORTH ₹15,000 CRORE")
    sids, alerts = run(con, [a])
    sc = con.execute("SELECT * FROM scores WHERE story_id=?", (sids[0],)).fetchone()
    assert sc["relevance"] == "holding" and sc["priority"] == "P1"
    assert len(alerts) == 1
    _, again = run(con, [a])                                   # same item again: no new story, no alert
    assert again == []


def test_same_news_from_two_channels_is_one_story_and_becomes_reported(con):
    a = item("telegram:share_market_news_livee", 1, "DIXON: CO WINS ORDER WORTH ₹1,200 CRORE FROM GOOGLE", minutes=0)
    b = item("telegram:marketindexviews", 7, "Dixon Technologies wins ₹1,200 crore order from Google", minutes=4)
    sids, _ = run(con, [a, b])
    assert len(set(sids)) == 1
    sc = con.execute("SELECT * FROM scores").fetchone()
    assert sc["reliability"] == "Reported"
    assert con.execute("SELECT source_count FROM stories").fetchone()[0] == 2


def test_watchlist_and_market_priorities(con):
    con.execute("INSERT INTO watchlists(name) VALUES ('w')")
    con.execute("INSERT INTO watchlist_members VALUES (1, 'INFY')"); con.commit()
    w = item("nse", 11, "Infosys bags USD 1.5 billion order from European bank", symbol="INFY")
    m = item("nse", 12, "Tata Steel board approves acquisition of 100% stake for Rs 2,500 crore", symbol="TATASTEEL", minutes=1)
    run(con, [w, m])
    pri = {r["symbol"]: (r["priority"], r["reliability"]) for r in con.execute(
        "SELECT st.symbol, sc.priority, sc.reliability FROM scores sc JOIN stories st ON st.id=sc.story_id")}
    assert pri["INFY"][0] == "P2" and pri["INFY"][1] == "Officially confirmed"
    assert pri["TATASTEEL"][0] in ("P3", "P4")


def test_priority_and_sentiment_are_independent():
    assert scoring.priority_from("holding", "High") == "P1"
    assert scoring.sentiment_from("negative", 90) == "Strongly Negative"
    assert scoring.sentiment_from("positive", 90) == "Strongly Positive"
    assert scoring.priority_from("market", "Low") == "P4"


def test_rumour_never_reaches_top_importance():
    rel, _ = scoring.reliability_from(["telegram:x"], ["Buzz that ABC may get a takeover offer"])
    assert rel == "Rumour"
    assert scoring.importance_from(90, rel) == "Medium"


def test_timestamps_are_checked():
    ok, note = scoring.check_timestamp(NOW + timedelta(hours=2), NOW)
    assert not ok and "future" in note
    assert scoring.check_timestamp(NOW - timedelta(minutes=5), NOW)[0]


def test_old_news_does_not_raise_breaking_alerts(con):
    con.execute("INSERT INTO holdings(symbol) VALUES ('YESBANK')"); con.commit()
    old = item("telegram:share_market_news_livee", 2, "YES BANK: SMBC TO BUY 24.99% STAKE, OPEN OFFER WORTH ₹15,000 CRORE", minutes=-600)
    _, alerts = run(con, [old])
    assert alerts == []                                        # stored and scored, but not a breaking alert


def test_adding_a_holding_rescores_existing_stories(con):
    a = item("telegram:share_market_news_livee", 3, "YES BANK: SMBC TO BUY 24.99% STAKE, OPEN OFFER WORTH ₹15,000 CRORE")
    run(con, [a])
    assert con.execute("SELECT relevance FROM scores").fetchone()[0] == "market"
    con.execute("INSERT INTO holdings(symbol) VALUES ('YESBANK')"); con.commit()
    pipeline.rescore_all(con, days=100000)
    assert con.execute("SELECT priority, relevance FROM scores").fetchone()[:] == ("P1", "holding")
