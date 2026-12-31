"""The AI layer with a fake model: report fields, number guardrail, fallbacks."""
from datetime import datetime

import pytest

from mit import db, pipeline
from mit.ai import agents, assistant
from mit.ai.provider import FakeProvider, NoProvider, OllamaProvider
from mit.analysis.symbols import SymbolMaster
from mit.models import IST, Item

NOW = datetime(2026, 12, 31, 10, 30, tzinfo=IST)


class Ctx:
    def __init__(self, con, sid):
        self.con, self.sid = con, sid

    def __getattr__(self, n):
        return getattr(self.con, n)


@pytest.fixture
def con(tmp_path):
    c = db.open_db(tmp_path / "t.db")
    it = Item(source="nse", source_id="1", time_ist=datetime(2026, 12, 31, 10, 0, tzinfo=IST),
              headline="Cupid Limited: Board approves expansion; expects Q3 revenue above Rs 281 crore",
              text="The company expects its highest ever quarterly revenue of over Rs 281 crore.", symbol="CUPID",
              company="Cupid Limited")
    pipeline.analyse_items([it], SymbolMaster())
    sids = pipeline.store_items(c, [it], fetched_at=NOW)
    pipeline.score_stories(c, sids, now=NOW)
    return Ctx(c, sids[0])


def test_rules_only_report_when_no_model(con):
    r = agents.build_report(con.con, con.sid, NoProvider())
    assert r["model"] == "rules" and "not running" in r["fundamental_impact"]
    assert r["observed_reaction"] == agents.NO_PRICE
    assert r["reliability"] == "Officially confirmed"
    for k in ("summary", "affected", "sentiment", "fundamental_impact", "trading_impact", "importance",
              "reliability", "confidence", "watch_next"):
        assert k in r


def test_model_report_fills_fields(con):
    fake = FakeProvider({
        "fundamental equity research": {"summary": "Cupid expects record quarterly revenue above Rs 281 crore.",
                                        "fundamental_impact": "Higher revenue could lift earnings if margins hold.",
                                        "sentiment": "Positive", "confidence": "Medium", "confidence_reason": "Company guidance only."},
        "institutional trader": {"trading_impact": "Could see buying interest; guidance is not results.",
                                 "risks": ["Guidance may not be met"], "watch_next": ["Q3 results"]}})
    r = agents.build_report(con.con, con.sid, fake)
    assert r["sentiment"] == "Positive" and r["confidence"] == "Medium"
    assert r["watch_next"] == ["Q3 results"] and r["checks"] == []
    assert len(fake.prompts) == 2 and "NEWS TEXT" in fake.prompts[0][1]


def test_invented_figures_are_discarded(con):
    fake = FakeProvider({"fundamental equity research": {"summary": "Revenue will be Rs 450 crore and EPS 12.5.",
                                                         "fundamental_impact": "Margins rise to 28%.",
                                                         "sentiment": "Strongly Positive", "confidence": "High",
                                                         "confidence_reason": "ok"},
                         "institutional trader": {"trading_impact": "Target 999.", "risks": [], "watch_next": []}})
    r = agents.build_report(con.con, con.sid, fake)
    assert r["summary"].startswith("Unclear") and r["fundamental_impact"].startswith("Unclear")
    assert r["trading_impact"].startswith("Unclear") and r["confidence"] == "Low"
    assert any("450" in c for c in r["checks"])


def test_numbers_check_accepts_source_figures():
    assert agents.unsupported_numbers("over Rs 281 crore", "revenue of over Rs 281 crore") == set()
    assert agents.unsupported_numbers("Rs 1,200 crore", "worth ₹1200 crore") == set()
    assert agents.unsupported_numbers("Rs 300 crore", "Rs 281 crore") == {"300"}


def test_report_saved_and_memory_written(con):
    r = agents.build_report(con.con, con.sid, NoProvider())
    agents.save_report(con.con, con.sid, r)
    assert agents.latest_report(con.con, con.sid)["story_id"] == con.sid
    assert con.execute("SELECT COUNT(*) FROM research_notes WHERE symbol='CUPID'").fetchone()[0] == 1


def test_assistant_searches_stored_items(con):
    out = assistant.answer(con.con, "Cupid revenue", NoProvider())
    assert out["sources"] and out["sources"][0]["symbol"] == "CUPID"
    assert assistant.answer(con.con, "zzzz", NoProvider())["sources"] == []


def test_ollama_must_be_local():
    with pytest.raises(ValueError):
        OllamaProvider("http://example.com:11434")
    for bad in ("http://127.0.0.1.evil.example:11434", "http://localhost.evil.example", "http://127.0.0.1@evil.example",
                "http://localhost:x@evil.example/", "https://example.com", "ftp://127.0.0.1", "http://", ""):
        with pytest.raises(ValueError):
            OllamaProvider(bad)
    assert OllamaProvider("http://localhost:11434").url == "http://localhost:11434"
    assert OllamaProvider("http://127.0.0.1:9").available() is False      # nothing listening: off, no crash
