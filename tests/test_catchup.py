"""New since you last caught up: lists, missed posts, the checked AI text and the larger first read."""
import json
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from mit import catchup, config, db, pipeline
from mit.ai.provider import FakeProvider, NoProvider
from mit.analysis.symbols import SymbolMaster
from mit.api import create_app
from mit.models import Item
from mit.service import Terminal
from test_today_and_search import BAD, GOOD, NOW


@pytest.fixture
def con(tmp_path):
    c = db.open_db(tmp_path / "t.db")
    c.execute("INSERT INTO holdings(symbol) VALUES ('INFY')"); c.commit()
    return c


def add(con, *stories, now=NOW):
    n = con.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
    items = [Item(source="telegram:chan", source_id=str(n + i + 1), time_ist=now - timedelta(hours=h), headline=f"{sym} {head}",
                  text=f"{sym} {head}", symbol=sym) for i, (sym, head, h) in enumerate(stories)]
    pipeline.analyse_items(items, SymbolMaster())
    pipeline.score_stories(con, pipeline.store_items(con, items, fetched_at=now), now=now)


THREE = (("TCS", GOOD, 1), ("WIPRO", BAD, 2), ("INFY", GOOD, 1.5))


def test_own_stocks_come_first_and_the_rest_is_a_count(con):
    add(con, *THREE, ("ITC", "holds its yearly staff day", 1))
    c = catchup.build(con, NOW)
    assert [s["symbol"] for s in c["mine"]] == ["INFY"] and {s["symbol"] for s in c["market"]} == {"TCS", "WIPRO"}
    assert c["total"] == 4 and c["rest"] == 1 and c["since"] == ""


def test_caught_up_clears_only_what_the_page_showed(con):
    add(con, *THREE)
    shown = catchup.build(con, NOW)["upto"]
    add(con, ("SBIN", GOOD, 0))                                    # arrives while the owner is reading
    catchup.caught_up(con, shown, NOW)
    c = catchup.build(con, NOW)
    assert [s["symbol"] for s in c["market"]] == ["SBIN"] and c["total"] == 1 and c["since"]
    left = {r[0] for r in con.execute("SELECT st.symbol FROM alerts a JOIN stories st ON st.id=a.story_id WHERE a.seen=0")}
    assert left == {"SBIN"}
    catchup.caught_up(con, 1, NOW)                                 # an old page can't move the marker back
    assert catchup.build(con, NOW)["total"] == 1
    catchup.caught_up(con, 10**9, NOW)                             # nor past the newest item
    add(con, ("HDFCBANK", GOOD, 0))
    assert catchup.build(con, NOW)["total"] == 1


def test_news_collected_late_is_still_new(con):
    """Posted before the click, collected after it."""
    add(con, *THREE)
    catchup.caught_up(con, 3, NOW)
    add(con, ("SBIN", GOOD, 30))
    assert [s["symbol"] for s in catchup.build(con, NOW)["market"]] == ["SBIN"]


def test_sectors_come_from_words_in_the_news(con):
    add(con, ("TCS", "wins software and IT services deal worth Rs 900 crore", 1))
    assert [g["name"] for g in catchup.build(con, NOW)["sectors"]] == ["IT and Technology"]


@pytest.mark.parametrize("last, ids, missed", [
    (100, range(101, 201), {}),                                    # exactly joined up
    (100, range(150, 250), {"chan": 49}),
    (100, [180, 150], {}),                                         # few posts with text: one read still covers them
    (100, range(60, 160), {}),
    (None, range(500, 600), {}),                                   # a new channel has no gap
    (100, [], {})])
def test_gaps(last, ids, missed):
    assert catchup.find_gaps({"chan": last} if last else {}, {"chan": list(ids)}) == missed


def test_a_gap_is_shown_until_caught_up(con):
    add(con, *THREE)
    catchup.note_gaps(con, {"chan": 49}, NOW)
    catchup.caught_up(con, 3, NOW)                                 # clicked on a page from before the gap
    assert [g["missed"] for g in catchup.build(con, NOW)["gaps"]] == [49]
    add(con, ("SBIN", GOOD, 0))
    catchup.caught_up(con, 4, NOW)
    assert catchup.build(con, NOW)["gaps"] == []


def test_ai_lines_need_figures_and_wording_from_their_own_story(con):
    add(con, *THREE)
    stories = catchup.due(con, NOW)
    assert stories[0]["symbol"] == "INFY" and len(stories) == 3
    at = {s["symbol"]: i for i, s in enumerate(stories, 1)}
    good = "INFY bagged an order worth Rs 1,200 crore."
    p = FakeProvider({"news update": {at["INFY"]: "x", str(at["INFY"]): good, str(at["TCS"]): "TCS bagged an order worth Rs 9,999 crore.",
                                      str(at["WIPRO"]): "Customers flee overseas while directors resign en masse.", "99": good}})
    assert catchup.write(con, p, stories, NOW) == 1
    c = catchup.build(con, NOW)
    assert [x["text"] for x in c["ai"]["lines"]] == [good] and c["ai"]["lines"][0]["label"] == "INFY"
    assert "a stock the investor follows" in p.prompts[0][1] and catchup.due(con, NOW) == []


def test_ai_text_is_rewritten_sparingly_and_hidden_after_catching_up(con):
    add(con, *THREE)
    line = {"1": "INFY has an order worth Rs 1,200 crore.", "2": ["not text"]}
    catchup.write(con, FakeProvider({"news update": line}), catchup.due(con, NOW), NOW)
    add(con, ("SBIN", GOOD, 0))
    assert catchup.build(con, NOW)["ai"]["newer"] == 1
    assert catchup.due(con, NOW) == [] and len(catchup.due(con, NOW + timedelta(minutes=31))) == 4
    catchup.caught_up(con, 4, NOW)
    c = catchup.build(con, NOW)
    assert c["ai"] is None and not c["ai_waiting"] and c["total"] == 0


def test_decorative_digits_are_read_and_pictures_are_left_out(con):
    add(con, ("INFY", "bags order worth Rs 𝟭,𝟮𝟬𝟬 crore", 1), ("TCS", GOOD, 1), ("WIPRO", BAD, 1), ("SBIN", GOOD, 1))
    con.execute("UPDATE news_items SET category='image' WHERE symbol='SBIN'"); con.commit()
    stories = catchup.due(con, NOW)
    assert {s["symbol"] for s in stories} == {"INFY", "TCS", "WIPRO"}
    infy = [s for s in stories if s["symbol"] == "INFY"]
    assert len(catchup.check({"1": "INFY has an order worth Rs 1,200 crore."}, infy)) == 1
    assert catchup.check(["junk"], infy) == []


def test_an_answer_with_nothing_usable_is_not_retried_or_shown(con):
    add(con, *THREE)
    assert catchup.build(con, NOW)["ai_waiting"]
    assert catchup.write(con, FakeProvider(), catchup.due(con, NOW), NOW) == 0
    c = catchup.build(con, NOW)
    assert c["ai"] is None and not c["ai_waiting"] and catchup.due(con, NOW) == []


def _terminal(tmp_path, mode, provider, **k):
    s = config.Settings(db_path=tmp_path / "live.db", mock_db_path=tmp_path / "mock.db", equity_csv=tmp_path / "none.csv", **k)
    return Terminal(s, mode, db.open_db(s.db_path if mode == "live" else s.mock_db_path), provider)


def test_after_a_start_100_posts_are_read_per_pinned_channel(tmp_path, monkeypatch):
    """With a stand-in reader: no Telegram client, session or login."""
    from mit.telegram import mock, readonly                        # mock first, so it keeps the real reader
    made = {}

    class Reader:
        channels, files, health = [NS(username="chan")], [], {}

        def __init__(self, **k):
            made.update(k)

        def fetch_new(self):
            return [readonly.TgMessage(5, "chan", i, (NOW - timedelta(minutes=i)).astimezone(), f"post {i}", "") for i in range(300, 400)]
    monkeypatch.setattr(readonly, "ReadOnlyTelegramReader", Reader)
    term = _terminal(tmp_path, "live", NoProvider())
    add(term.con, ("TCS", GOOD, 1))                                # post 1 of the channel
    assert len(term._collect_account()) == 100
    assert made == {"first_run_limit": 100}
    assert [(g["channel"], g["missed"]) for g in catchup.gaps(term.con)] == [("chan", 298)]


def test_the_api_serves_the_list_and_takes_the_click(tmp_path):
    term = _terminal(tmp_path, "mock", NoProvider())
    term.cycle()
    c = TestClient(create_app(term), base_url="http://127.0.0.1:8050")
    got = c.get("/api/catchup").json()
    assert got["total"] and got["mine"] and "body" not in json.dumps([list(s) for s in got["mine"] + got["market"]])
    n = c.get("/api/status").json()["counts"]
    assert n["unseen_alerts"] >= n["unseen_mine"]
    assert c.post("/api/catchup/done", json={"upto": got["upto"]}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/catchup/done", json={"upto": -1}).status_code == 422
    assert c.post("/api/catchup/done", json={"upto": got["upto"]}).status_code == 200
    assert c.get("/api/catchup").json()["total"] == 0 and c.get("/api/alerts?unseen=1").json() == []


def test_the_summary_is_written_before_single_stories(tmp_path):
    term = _terminal(tmp_path, "mock", FakeProvider({"news update": {"1": "nothing useful"}}))
    assert term._write_digest() is False                           # nothing collected yet
    term.cycle()
    assert term._write_digest() is True and term._write_digest() is False
