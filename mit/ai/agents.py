"""The six analysis agents and the nine-field intelligence report.

Agents work only on text already stored in the local database. None of them
has tools, network access, or any route to Telegram, the exchanges or a broker;
a model's output is data that fills report fields and nothing else.

  1 Breaking news     rule scorer verdict (significance, event type)
  4 Market impact     companies, sectors from the company table
  6 Verification      source reliability from which sources carry the story
  2 Fundamental       LLM: summary, business impact, sentiment, confidence
  3 Trading           LLM: potential short-term impact, risks, what to watch
  5 Research memory   past notes for the company in, a dated note out

Guardrail: every number in model text must appear in the source text, or the
field is discarded and marked Unclear. Observed market reaction is never filled
without an authorised price source.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from .. import db as dbm
from ..intel.scoring import SENTIMENTS
from ..models import IST
from .provider import Provider

PROMPT_VERSION = "2027-01-01.v1"
NO_PRICE = "No observed market reaction is measured for news stories. Prices on My Stocks are not linked to this story."

ROLE_FUND = ("You are a senior fundamental equity research analyst covering Indian listed companies. "
             "Work ONLY from the news text given. Never invent figures, dates or events. If the text does not "
             "support a conclusion, say it is unclear. Answer in JSON.")
ROLE_TRADE = ("You are an experienced institutional trader in Indian equities. Describe POTENTIAL short-term "
              "implications only, from the news text given; you have no price data, so never claim the stock "
              "moved. Positive news is never a guaranteed bullish signal: always say what could go against it. "
              "Never invent figures. Answer in JSON.")

FUND_SCHEMA = ('{"summary": "2 sentences, what happened", "fundamental_impact": "effect on revenue, earnings, '
               'margins, operations, valuation; say unclear if the text does not say", '
               '"sentiment": "one of ' + " | ".join(SENTIMENTS) + '", "confidence": "High | Medium | Low", '
               '"confidence_reason": "what the evidence does and does not show"}')
TRADE_SCHEMA = ('{"trading_impact": "possible short-term reaction and why, clearly potential", '
                '"risks": ["what could go against it"], "watch_next": ["follow-up developments to monitor"]}')

NUM = re.compile(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> set[str]:
    out = set()
    for n in NUM.findall(text or ""):
        v = n.replace(",", "").rstrip(".")
        if len(v.replace(".", "")) >= 2 or "." in v:     # ignore single digits ("1 of 2", "Q3")
            out.add(v)
    return out


def unsupported_numbers(model_text: str, source_text: str) -> set[str]:
    src = numbers_in(source_text)
    src_norm = {s.rstrip("0").rstrip(".") if "." in s else s for s in src}
    bad = set()
    for n in numbers_in(model_text):
        k = n.rstrip("0").rstrip(".") if "." in n else n
        if n not in src and k not in src_norm:
            bad.add(n)
    return bad


def _story(con, sid):
    items = con.execute("""SELECT n.*, m.rule_score, m.direction, m.event_type AS ev, m.reasons
                           FROM news_items n LEFT JOIN item_meta m ON m.item_id=n.id
                           WHERE n.story_id=? ORDER BY n.published_at""", (sid,)).fetchall()
    score = con.execute("SELECT * FROM scores WHERE story_id=?", (sid,)).fetchone()
    syms = [r[0] for r in con.execute("""SELECT DISTINCT ic.symbol FROM item_companies ic JOIN news_items n
                                         ON n.id=ic.item_id WHERE n.story_id=?""", (sid,))]
    return items, score, syms


def breaking_news_agent(items, score) -> dict:
    best = max(items, key=lambda r: r["rule_score"] or 0)
    return {"significant": (score["importance"] in ("High", "Critical")) if score else False,
            "event_type": best["ev"] or "other", "rule_score": best["rule_score"] or 0,
            "why": json.loads(best["reasons"] or "[]")[:4]}


def market_impact_agent(con, syms) -> dict:
    comps = []
    sectors = set()
    for s in syms:
        r = con.execute("SELECT name, sector, industry FROM companies WHERE symbol=?", (s,)).fetchone()
        comps.append({"symbol": s, "name": (r["name"] if r else ""), "sector": (r["sector"] if r else "")})
        if r and (r["sector"] or r["industry"]):
            sectors.add(r["sector"] or r["industry"])
    return {"companies": comps, "sectors": sorted(sectors)}


def verification_agent(items, score) -> dict:
    srcs = sorted({r["source"] for r in items})
    reasons = [x for x in json.loads(score["reasons"] or "[]") if x.startswith("reliability:")] if score else []
    return {"reliability": score["reliability"] if score else "Unverified",
            "sources": srcs, "reason": reasons[0].split(":", 1)[1].strip() if reasons else "",
            "timestamp_issues": [r["timestamp_note"] for r in items if not r["timestamp_ok"]]}


def memory_agent_recall(con, syms, limit=5) -> list[dict]:
    out = []
    for s in syms[:3]:
        for r in con.execute("SELECT noted_at, kind, text FROM research_notes WHERE symbol=? ORDER BY noted_at DESC LIMIT ?",
                             (s, limit)):
            out.append({"symbol": s, "date": r["noted_at"][:10], "kind": r["kind"], "text": r["text"]})
    return out


def memory_agent_write(con, sid, syms, summary, link):
    now = datetime.now(IST).isoformat()
    with dbm.lock:
        for s in syms[:3]:
            if not con.execute("SELECT 1 FROM research_notes WHERE story_id=? AND symbol=?", (sid, s)).fetchone():
                con.execute("INSERT INTO research_notes(symbol, noted_at, kind, text, story_id, source_link) VALUES (?,?,?,?,?,?)",
                            (s, now, "event", summary[:600], sid, link))
        con.commit()


def _source_block(items) -> str:
    parts = []
    for i, r in enumerate(items[:6], 1):
        parts.append(f"[{i}] {r['source']} at {r['published_at'][:16]} IST\n{r['headline']}\n{(r['body'] or '')[:1500]}")
    return "\n\n".join(parts)


def build_report(con, sid: int, provider: Provider) -> dict:
    items, score, syms = _story(con, sid)
    if not items:
        raise ValueError(f"story {sid} has no items")
    a1 = breaking_news_agent(items, score)
    a4 = market_impact_agent(con, syms)
    a6 = verification_agent(items, score)
    memory = memory_agent_recall(con, syms)
    source_text = "\n".join((r["headline"] or "") + "\n" + (r["body"] or "") for r in items)
    first = items[0]
    report = {
        "story_id": sid,
        "summary": first["headline"],
        "affected": {"companies": a4["companies"], "sectors": a4["sectors"]},
        "sentiment": score["sentiment"] if score else "Unclear",
        "fundamental_impact": "Not analysed: the local AI model is not running.",
        "trading_impact": "Not analysed: the local AI model is not running.",
        "observed_reaction": NO_PRICE,
        "importance": score["importance"] if score else "Low",
        "priority": score["priority"] if score else "P4",
        "reliability": a6["reliability"],
        "reliability_reason": a6["reason"],
        "confidence": "Low",
        "confidence_reason": "Rule-based scoring only; no model analysis.",
        "watch_next": [],
        "risks": [],
        "agents": {"breaking_news": a1, "market_impact": a4, "verification": a6, "memory_used": memory},
        "model": "rules",
        "checks": [],
    }
    if not provider.available():
        return report
    context = (f"Company/companies: {', '.join(syms) or 'none identified'}\n"
               f"Event type (rule engine): {a1['event_type']}\nSource reliability: {a6['reliability']} ({a6['reason']})\n"
               f"Earlier notes on this company: {json.dumps(memory, ensure_ascii=False) if memory else 'none'}\n\n"
               f"NEWS TEXT:\n{_source_block(items)}")
    report["model"] = getattr(provider, "model", provider.name)
    try:
        f = provider.complete_json(ROLE_FUND, context + "\n\nReply with JSON exactly like: " + FUND_SCHEMA)
    except Exception as e:                       # a model failure never loses the story
        report["checks"].append(f"fundamental agent failed: {e.__class__.__name__}")
        f = {}
    try:
        t = provider.complete_json(ROLE_TRADE, context + "\n\nReply with JSON exactly like: " + TRADE_SCHEMA)
    except Exception as e:
        report["checks"].append(f"trading agent failed: {e.__class__.__name__}")
        t = {}

    def take(field, value, kind="text"):
        if not value:
            return None
        txt = " ".join(value) if isinstance(value, list) else str(value)
        bad = unsupported_numbers(txt, source_text)
        if bad:
            report["checks"].append(f"{field}: discarded, it had figures not in the source ({', '.join(sorted(bad))})")
            return "UNCLEAR"
        return value

    for field, val in (("summary", f.get("summary")), ("fundamental_impact", f.get("fundamental_impact")),
                       ("trading_impact", t.get("trading_impact")), ("confidence_reason", f.get("confidence_reason"))):
        got = take(field, val)
        if got == "UNCLEAR":
            report[field] = "Unclear: the model's answer included figures not found in the source, so it was discarded."
            report["confidence"] = "Low"
        elif got:
            report[field] = got
    for field in ("watch_next", "risks"):
        val = t.get(field)
        if isinstance(val, list):
            got = take(field, val)
            report[field] = [str(x) for x in got][:6] if got and got != "UNCLEAR" else []
    if f.get("sentiment") in SENTIMENTS:
        report["sentiment"] = f["sentiment"]
    if f.get("confidence") in ("High", "Medium", "Low") and not any("discarded" in c for c in report["checks"]):
        report["confidence"] = f["confidence"]
    if a6["reliability"] in ("Unverified", "Rumour") and report["confidence"] == "High":
        report["confidence"] = "Medium"
        report["checks"].append("confidence capped: the source is not confirmed")
    return report


def save_report(con, sid: int, report: dict):
    with dbm.lock:
        con.execute("INSERT INTO analyses(story_id, agent, model, prompt_version, report, created_at) VALUES (?,?,?,?,?,?)",
                    (sid, "orchestrator", report["model"], PROMPT_VERSION, json.dumps(report, ensure_ascii=False),
                     datetime.now(IST).isoformat()))
        con.commit()
    syms = [c["symbol"] for c in report["affected"]["companies"]]
    link = con.execute("SELECT n.link FROM stories s JOIN news_items n ON n.id=s.first_item_id WHERE s.id=?",
                       (sid,)).fetchone()
    memory_agent_write(con, sid, syms, report["summary"] if isinstance(report["summary"], str) else "", link[0] if link else "")


def latest_report(con, sid: int) -> dict | None:
    r = con.execute("SELECT report FROM analyses WHERE story_id=? ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    return json.loads(r[0]) if r else None
