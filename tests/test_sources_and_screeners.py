"""Live mode fetches nothing until a source is switched on, and the Screeners page only links out."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from mit import config, db
from mit.ai.provider import NoProvider
from mit.api import create_app
from mit.ingest import bse, nse, telegram_public
from mit.service import Terminal

WEB = Path(__file__).resolve().parent.parent / "mit" / "web"


def live(tmp_path):
    s = config.Settings(db_path=tmp_path / "live.db", equity_csv=tmp_path / "none.csv", use_bse=False,
                        telegram_account_enabled=False)
    term = Terminal(s, "live", db.open_db(s.db_path), NoProvider())
    return term, TestClient(create_app(term), base_url="http://127.0.0.1:8050")


def test_a_new_live_terminal_fetches_nothing_until_a_source_is_on(tmp_path, monkeypatch):
    calls = []
    for mod, name in ((nse, "nse"), (bse, "bse"), (telegram_public, "tg")):
        monkeypatch.setattr(mod, "fetch", lambda *a, _n=name, **k: calls.append((_n, *a[:1])) or [])
    term, c = live(tmp_path)
    term.cycle()
    assert calls == [] and c.get("/api/status").json()["sources_on"] is False

    src = {r["name"]: r["id"] for r in c.get("/api/sources").json()["sources"]}
    c.post(f"/api/sources/{src['cnbc_tv18']}", json={"authorized": True})
    term.cycle()
    assert calls == [("tg", "cnbc_tv18")] and c.get("/api/status").json()["sources_on"] is True


def test_a_choice_to_switch_nse_on_survives_a_restart(tmp_path):
    term, c = live(tmp_path)
    nse_row = next(r for r in c.get("/api/sources").json()["sources"] if r["kind"] == "nse")
    assert nse_row["authorized"] == 0
    c.post(f"/api/sources/{nse_row['id']}", json={"authorized": True})
    term.con.close()
    _, again = live(tmp_path)
    assert next(r for r in again.get("/api/sources").json()["sources"] if r["kind"] == "nse")["authorized"] == 1


def test_screeners_are_unique_links_and_nothing_is_fetched_from_stockscans():
    js = (WEB / "screeners.js").read_text(encoding="utf-8")
    paths = re.findall(r'^    \["[^"]+", "([^"]+)", "[^"]+"\],$', js, re.M)
    assert len(paths) == len(set(paths)) == 55
    assert all(re.fullmatch(r"(scans/popular|technical-scans/pre-built)/[\w+-]+", p) for p in paths)
    assert 'const SS = "https://www.stockscans.in";' in js and 'rel="noopener noreferrer"' in js
    assert set(re.findall(r'\b(?:api|fetch|post)\(([^)]*)\)', js)) == {'"/api/holdings"', '"/api/watchlists"'}
    package = [p for p in WEB.parent.rglob("*.py") if "stockscans" in p.read_text(encoding="utf-8").lower()]
    assert package == []                                  # the server never talks to it
