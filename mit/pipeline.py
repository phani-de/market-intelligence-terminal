"""Ingest -> normalise -> map companies -> classify -> store -> score -> alert.

All writes go to the local SQLite database. The AI layer reads from it later.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta

from . import db as dbm
from .analysis import classifier
from .analysis.dedupe import jaccard, tokens
from .analysis.symbols import SymbolMaster
from .intel import scoring
from .models import IST, Item

log = logging.getLogger("mit.pipeline")
STORY_WINDOW = timedelta(hours=12)


# a post about one of these is its own story, never a follow-up on the company before it
OWN_TOPIC = re.compile(r"\b(gst|rbi|sebi|nifty|sensex|gdp|cpi|wpi|iip|pmi|inflation|rupee|crude|budget|govt|government|india|us|china|fed)\b", re.I)

OWN_SUBJECT = re.compile(r"[A-Z][\w&.' ]{2,50}(?::|\s[–-])\s")       # "Capital SFB Dec Update: ..." names its own subject


def carry_context(items, within_min=3):
    """Flash channels split one story over back-to-back posts; a follow-up with no company
    inherits the previous post's company if it came within a few minutes (never chained)."""
    by_ch = {}
    for it in sorted(items, key=lambda i: i.time_ist):
        if not it.source.startswith("telegram"):
            continue
        prev = by_ch.get(it.source)
        if (not it.symbol and not it.company and prev and prev.symbol and "context_from" not in prev.extra
                and not OWN_TOPIC.search(it.headline) and not OWN_SUBJECT.match(it.headline)
                and (it.time_ist - prev.time_ist).total_seconds() <= within_min * 60):
            it.symbol, it.company = prev.symbol, prev.company
            it.extra["context_from"] = prev.uid
        by_ch[it.source] = it


def analyse_items(items, symbols: SymbolMaster):
    symbols.learn_from(items)
    for it in items:
        symbols.resolve(it)
    carry_context(items)
    classifier.apply(items)
    return items


def _hash(it) -> str:
    return hashlib.sha256((it.headline + "\n" + it.text).encode("utf-8")).hexdigest()[:32]


def holdings_and_watchlist(con) -> tuple[set[str], set[str]]:
    h = {r[0] for r in con.execute("SELECT symbol FROM holdings")}
    w = {r[0] for r in con.execute("SELECT DISTINCT symbol FROM watchlist_members")}
    return h, w


def _find_story(con, it, now_iso):
    if not it.symbol:
        return None
    since = (it.time_ist - STORY_WINDOW).isoformat()
    rows = con.execute("""SELECT s.id, s.event_type, n.headline, n.body FROM stories s
                          JOIN news_items n ON n.id = s.first_item_id
                          WHERE s.symbol = ? AND s.first_seen >= ? ORDER BY s.first_seen DESC LIMIT 20""",
                       (it.symbol, since)).fetchall()
    tk = tokens(it.headline + " " + it.text[:200])
    for r in rows:
        if (it.event_type and it.event_type == r["event_type"] and it.event_type not in ("other", "routine")) or \
                jaccard(tk, tokens((r["headline"] or "") + " " + (r["body"] or "")[:200])) >= 0.35:
            return r["id"]
    return None


def store_items(con, items, fetched_at: datetime | None = None) -> list[int]:
    """Insert items not seen before; attach each to a story. Returns ids of touched stories."""
    fetched_at = fetched_at or datetime.now(IST)
    touched = set()
    with dbm.lock:
        for it in sorted(items, key=lambda i: i.time_ist):
            if con.execute("SELECT 1 FROM news_items WHERE uid=?", (it.uid,)).fetchone():
                continue
            ok, note = scoring.check_timestamp(it.time_ist, fetched_at)
            mock = bool(it.extra.get("is_mock"))
            cur = con.execute(
                """INSERT INTO news_items(uid, source, source_id, published_at, fetched_at, headline, body, link,
                   category, company, symbol, timestamp_ok, timestamp_note, is_mock, content_hash)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (it.uid, it.source, it.source_id, it.time_ist.isoformat(), fetched_at.isoformat(), it.headline,
                 it.text, it.link, it.category, it.company, it.symbol, int(ok), note, int(mock), _hash(it)))
            item_id = cur.lastrowid
            syms = [it.symbol] if it.symbol else []
            syms += [s for s in it.extra.get("other_symbols", []) if s not in syms]
            for i, s in enumerate(syms):
                con.execute("INSERT OR IGNORE INTO item_companies VALUES (?,?,?,?)",
                            (item_id, s, "context" if it.extra.get("context_from") else "name match",
                             0.9 if i == 0 else 0.6))
            con.execute("INSERT OR IGNORE INTO item_meta VALUES (?,?,?,?,?)",
                        (item_id, it.score, it.direction, it.event_type, json.dumps(it.reasons[:8])))
            # same news already seen elsewhere? (exact text from another source, or same company + event)
            dup = con.execute("SELECT story_id FROM news_items WHERE content_hash=? AND id<>? AND story_id IS NOT NULL",
                              (_hash(it), item_id)).fetchone()
            sid = dup[0] if dup else _find_story(con, it, fetched_at.isoformat())
            if sid:
                con.execute("UPDATE stories SET updated_at=?, source_count=source_count+1 WHERE id=?",
                            (fetched_at.isoformat(), sid))
            else:
                sid = con.execute("""INSERT INTO stories(first_item_id, symbol, event_type, first_seen, updated_at)
                                     VALUES (?,?,?,?,?)""",
                                  (item_id, it.symbol, it.event_type, it.time_ist.isoformat(),
                                   fetched_at.isoformat())).lastrowid
            con.execute("UPDATE news_items SET story_id=? WHERE id=?", (sid, item_id))
            touched.add(sid)
        con.commit()
    return sorted(touched)


def story_symbols(con, sid: int) -> list[str]:
    return [r[0] for r in con.execute("""SELECT DISTINCT ic.symbol FROM item_companies ic
                                         JOIN news_items n ON n.id = ic.item_id WHERE n.story_id=?""", (sid,))]


def score_stories(con, story_ids, now: datetime | None = None, replay: bool = False,
                  quiet: bool = False) -> list[dict]:
    """(Re)score stories; raise an alert when a story first reaches P1-P3, its priority rises,
    or an exchange filing confirms it. Returns the new alerts.
    replay=True (mock mode): each story counts as arriving now, so saved news can raise alerts."""
    now = now or datetime.now(IST)
    holds, watch = holdings_and_watchlist(con)
    alerts = []
    with dbm.lock:
        for sid in story_ids:
            items = con.execute("""SELECT n.*, m.rule_score, m.direction, m.event_type AS ev, m.reasons
                                   FROM news_items n LEFT JOIN item_meta m ON m.item_id = n.id
                                   WHERE n.story_id=? ORDER BY n.published_at""", (sid,)).fetchall()
            if not items:
                continue
            syms = story_symbols(con, sid)
            relevance = "holding" if set(syms) & holds else "watchlist" if set(syms) & watch else "market"
            best = max(items, key=lambda r: r["rule_score"] or 0)
            rel, rel_why = scoring.reliability_from([r["source"] for r in items],
                                                    [r["headline"] + " " + (r["body"] or "") for r in items])
            imp = scoring.importance_from(best["rule_score"] or 0, rel)
            roundup = len(syms) >= 4
            if roundup and imp in ("High", "Critical"):
                imp = "Medium"                  # "Stocks to watch: A, B, C, D" is not news about one company
            sent = scoring.sentiment_from(best["direction"] or "unknown", best["rule_score"] or 0)
            pri = scoring.priority_from(relevance, imp)
            first_pub = datetime.fromisoformat(items[0]["published_at"])
            fresh = (replay or scoring.is_fresh(first_pub, now)) and bool(items[0]["timestamp_ok"])
            reasons = json.loads(best["reasons"] or "[]")
            reasons.append(f"reliability: {rel_why}")
            if roundup:
                reasons.append(f"round-up naming {len(syms)} stocks (importance capped)")
            if relevance != "market":
                reasons.append(f"affects your {'holdings' if relevance == 'holding' else 'watchlist'}: "
                               + ", ".join(sorted(set(syms) & (holds if relevance == 'holding' else watch))))
            prev = con.execute("SELECT priority, reliability FROM scores WHERE story_id=?", (sid,)).fetchone()
            con.execute("""INSERT INTO scores(story_id, priority, importance, sentiment, reliability, rule_score,
                           relevance, reasons, updated_at) VALUES (?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(story_id) DO UPDATE SET priority=excluded.priority,
                           importance=excluded.importance, sentiment=excluded.sentiment,
                           reliability=excluded.reliability, rule_score=excluded.rule_score,
                           relevance=excluded.relevance, reasons=excluded.reasons, updated_at=excluded.updated_at""",
                        (sid, pri, imp, sent, rel, best["rule_score"] or 0, relevance, json.dumps(reasons),
                         now.isoformat()))
            reason = None
            if pri != "P4" and not quiet:
                if prev is None:
                    reason = "new" if fresh else None
                elif pri < prev["priority"]:
                    reason = f"priority rose from {prev['priority']}"
                elif rel == "Officially confirmed" and prev["reliability"] != rel:
                    reason = "now confirmed by an exchange filing"
            if reason:
                aid = con.execute("INSERT INTO alerts(story_id, priority, reason, created_at) VALUES (?,?,?,?)",
                                  (sid, pri, reason, now.isoformat())).lastrowid
                alerts.append({"id": aid, "story_id": sid, "priority": pri, "reason": reason})
        con.commit()
    return alerts


RULES_VERSION = "2027-01-01.3"


def reclassify(con, symbols: SymbolMaster, days: int = 3, force: bool = False) -> int:
    """Apply improved rules to recent Telegram posts already stored. Run once per RULES_VERSION. Raises no alerts."""
    if not force and dbm.get_setting(con, "rules_version") == RULES_VERSION:
        return 0
    since = (datetime.now(IST) - timedelta(days=days)).isoformat()
    rows = con.execute("SELECT * FROM news_items WHERE source LIKE 'telegram:%' AND published_at >= ? ORDER BY published_at, id",
                       (since,)).fetchall()
    items = [Item(source=r["source"], source_id=r["source_id"], time_ist=datetime.fromisoformat(r["published_at"]),
                  headline=r["headline"], text=r["body"], link=r["link"], category=r["category"]) for r in rows]
    analyse_items(items, symbols)
    touched = set()
    with dbm.lock:
        for r, it in zip(rows, items):
            con.execute("INSERT INTO news_fts(news_fts, rowid, headline, body, symbol) VALUES ('delete',?,?,?,?)",
                        (r["id"], r["headline"], r["body"], r["symbol"]))
            con.execute("UPDATE news_items SET symbol=?, company=? WHERE id=?", (it.symbol, it.company, r["id"]))
            con.execute("INSERT INTO news_fts(rowid, headline, body, symbol) VALUES (?,?,?,?)", (r["id"], r["headline"], r["body"], it.symbol))
            con.execute("DELETE FROM item_companies WHERE item_id=?", (r["id"],))
            for i, s in enumerate(dict.fromkeys([it.symbol, *it.extra.get("other_symbols", [])])):
                if s:
                    con.execute("INSERT INTO item_companies VALUES (?,?,?,?)",
                                (r["id"], s, "context" if it.extra.get("context_from") else "name match", 0.9 if i == 0 else 0.6))
            con.execute("INSERT OR REPLACE INTO item_meta VALUES (?,?,?,?,?)",
                        (r["id"], it.score, it.direction, it.event_type, json.dumps(it.reasons[:8])))
            con.execute("UPDATE stories SET symbol=?, event_type=? WHERE first_item_id=?", (it.symbol, it.event_type, r["id"]))
            touched.add(r["story_id"])
        con.commit()
    score_stories(con, sorted(t for t in touched if t), quiet=True)
    dbm.set_setting(con, "rules_version", RULES_VERSION)
    return len(rows)


def rescore_all(con, days: int = 3, quiet: bool = False):
    """After holdings or watchlists change, recompute recent stories' priority (no new alerts for old news)."""
    since = (datetime.now(IST) - timedelta(days=days)).isoformat()
    ids = [r[0] for r in con.execute("SELECT id FROM stories WHERE first_seen >= ?", (since,))]
    return score_stories(con, ids, quiet=quiet)
