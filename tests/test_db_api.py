"""Database migrations and the dashboard API on mock data."""
import pytest
from fastapi.testclient import TestClient

from mit import config, db
from mit.ai.provider import NoProvider
from mit.api import create_app
from mit.service import Terminal


def test_migrations_apply_once_and_back_up(tmp_path):
    p = tmp_path / "x.db"
    con = db.open_db(p)
    con.execute("INSERT INTO holdings(symbol) VALUES ('INFY')"); con.commit()
    assert db.migrate(con, p) == []                            # nothing new
    names = {r[0] for r in con.execute("SELECT name FROM schema_migrations")}
    assert {"001_init.sql", "002_item_meta.sql"} <= names
    assert con.execute("SELECT COUNT(*) FROM holdings").fetchone()[0] == 1


@pytest.fixture
def client(tmp_path, monkeypatch):
    s = config.Settings(db_path=tmp_path / "live.db", mock_db_path=tmp_path / "mock.db", equity_csv=tmp_path / "none.csv")
    con = db.open_db(s.mock_db_path)
    term = Terminal(s, "mock", con, NoProvider())
    term.cycle()
    return TestClient(create_app(term)), term


def test_status_says_mock_and_account_not_connected(client):
    c, _ = client
    st = c.get("/api/status").json()
    assert st["is_mock"] is True and st["counts"]["items"] > 0
    assert "mock" in st["telegram_account"]


def test_feed_items_are_flagged_mock(client):
    c, _ = client
    feed = c.get("/api/feed").json()
    assert feed and all(f["is_mock"] == 1 for f in feed)


def test_holdings_watchlists_and_alerts(client):
    c, _ = client
    assert c.post("/api/holdings", json={"symbol": "infy", "quantity": 10}).status_code == 200
    assert any(h["symbol"] == "INFY" for h in c.get("/api/holdings").json())
    assert c.post("/api/holdings", json={"symbol": "bad symbol!"}).status_code == 400
    c.post("/api/watchlists", json={"name": "Banks"})
    wid = next(w["id"] for w in c.get("/api/watchlists").json() if w["name"] == "Banks")
    c.post(f"/api/watchlists/{wid}/symbols", json={"symbol": "HDFCBANK"})
    assert "HDFCBANK" in next(w for w in c.get("/api/watchlists").json() if w["id"] == wid)["symbols"]
    alerts = c.get("/api/alerts?unseen=1").json()
    assert alerts and all(a["priority"] in ("P1", "P2", "P3") for a in alerts)
    c.post("/api/alerts/seen-all")
    assert c.get("/api/alerts?unseen=1").json() == []


def test_story_has_nine_field_report_after_analysis(client):
    c, term = client
    sid = c.get("/api/feed?priority=P1,P2,P3").json()[0]["story_id"]
    from mit.ai import agents
    agents.save_report(term.con, sid, agents.build_report(term.con, sid, term.provider))
    rep = c.get(f"/api/story/{sid}").json()["report"]
    assert rep["observed_reaction"].startswith("No observed market reaction")


def test_settings_cannot_touch_telegram_account(client):
    c, term = client
    acct = term.con.execute("INSERT INTO sources(kind, name, authorized) VALUES ('telegram_account','x',0)").lastrowid
    term.con.commit()
    assert c.post(f"/api/sources/{acct}", json={"authorized": True}).status_code == 400
    pub = term.con.execute("SELECT id FROM sources WHERE kind='telegram_public' LIMIT 1").fetchone()[0]
    assert c.post(f"/api/sources/{pub}", json={"authorized": True}).status_code == 200


def test_dashboard_page_served(client):
    c, _ = client
    assert "Market Intelligence" in c.get("/").text
    assert c.get("/static/app.js").status_code == 200


def test_port_check_detects_a_busy_port():
    import socket
    from mit.cli import port_in_use
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); s.listen()
        busy = s.getsockname()[1]
        assert port_in_use(busy)
    assert not port_in_use(busy)


def test_story_drawer_starts_hidden():
    """Regression: .drawer{display:flex} overrode the hidden attribute, so an empty drawer showed on load."""
    from pathlib import Path
    web = Path(__file__).resolve().parent.parent / "mit" / "web"
    assert '<aside id="drawer" class="drawer" hidden>' in (web / "index.html").read_text(encoding="utf-8")
    css = (web / "styles.css").read_text(encoding="utf-8")
    assert "[hidden]{display:none !important}" in css and ".drawer[hidden]" in css
