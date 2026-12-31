"""Research assistant: answers from stored news and research notes only, and cites them."""
from __future__ import annotations

import re

from .provider import Provider

ROLE = ("You are a research assistant for Indian equities. Answer ONLY from the numbered stored items given. "
        "Cite items like [2]. If they do not answer the question, say so plainly. Never invent figures. Answer in JSON: "
        '{"answer": "...", "cited": [numbers]}')


def search(con, question: str, limit: int = 8) -> list[dict]:
    words = [w for w in re.findall(r"[A-Za-z0-9]{2,}", question)][:12]
    if not words:
        return []
    q = " OR ".join(f'"{w}"' for w in words)
    rows = con.execute("""SELECT n.id, n.story_id, n.source, n.published_at, n.headline, n.body, n.link, n.symbol, n.is_mock
                          FROM news_fts f JOIN news_items n ON n.id=f.rowid WHERE news_fts MATCH ?
                          ORDER BY bm25(news_fts) LIMIT ?""", (q, limit)).fetchall()
    return [dict(r) for r in rows]


def answer(con, question: str, provider: Provider) -> dict:
    hits = search(con, question)
    if not hits:
        return {"answer": "Nothing stored matches that question yet.", "sources": [], "model": "search"}
    if not provider.available():
        return {"answer": f"{len(hits)} stored items match. The local AI model is not running, so here are the matches.",
                "sources": hits, "model": "search"}
    block = "\n\n".join(f"[{i}] {h['source']} {h['published_at'][:16]} {h['symbol']}\n{h['headline']}\n{(h['body'] or '')[:800]}"
                        for i, h in enumerate(hits, 1))
    try:
        out = provider.complete_json(ROLE, f"Question: {question}\n\nStored items:\n{block}")
    except Exception as e:
        return {"answer": f"The local model failed ({e.__class__.__name__}). Matching items are listed.",
                "sources": hits, "model": "search"}
    return {"answer": str(out.get("answer", "")), "sources": hits, "cited": out.get("cited", []),
            "model": getattr(provider, "model", provider.name)}
