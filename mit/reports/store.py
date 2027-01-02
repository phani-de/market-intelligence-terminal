"""Files and reports in the database and under data/reports (git-ignored)."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from .. import db as dbm
from ..models import IST, Item, to_ist
from . import extract, images, lines, parse, summary

MAX_TRIES = 3


RULES_VERSION = "2027-01-01.3"          # raise it when parse.py improves: stored reports are read again at the next start


def folder(data: Path) -> Path:
    return Path(data) / "reports"


def note_files(con, files) -> int:
    """Remember images and PDFs seen in posts, to be downloaded in the background."""
    with dbm.lock:
        before = con.total_changes
        from ..telegram.guard import MAX_FILE
        for f in files:
            con.execute("""INSERT OR IGNORE INTO attachments(channel, message_id, posted_at, kind, name, size, caption, link, status)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (f.channel_username, f.message_id, to_ist(f.time_utc).isoformat(), f.kind, f.name, f.size, f.caption,
                         f.link, "waiting" if f.size <= MAX_FILE[f.kind] else "too_large"))
        con.commit()
        return con.total_changes - before


def next_file(con):
    """Research PDFs before images, newest first. Files that failed once go to the back."""
    return con.execute("""SELECT * FROM attachments WHERE status='waiting'
                          ORDER BY tries, kind='pdf' DESC, posted_at DESC, message_id DESC LIMIT 1""").fetchone()


def finish_file(con, att_id: int, status: str, error: str = ""):
    with dbm.lock:
        con.execute("UPDATE attachments SET status=?, error=?, tries=tries+1 WHERE id=?", (status, error[:200], att_id))
        con.commit()


def fail_file(con, att, error: str):
    finish_file(con, att["id"], "failed" if att["tries"] + 1 >= MAX_TRIES else "waiting", error)


def save_bytes(data_dir: Path, kind: str, data: bytes) -> Path:
    """Write a download under its own hash, after checking that it really is what it claims to be."""
    if kind == "pdf":
        ok, ext = b"%PDF-" in data[:1024], ".pdf"
    else:
        ok, ext = data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n", ".png" if data[:1] == b"\x89" else ".jpg"
    if not ok:
        raise extract.Unreadable(f"the file is not a real {kind}")
    d = folder(data_dir) / ("telegram" if kind == "pdf" else "images")
    d.mkdir(parents=True, exist_ok=True)
    p = d / (hashlib.sha256(data).hexdigest() + ext)
    if not p.exists():
        p.write_bytes(data)
    return p


def add_report(con, symbols, path: Path, *, file_name: str, source: str, link: str = "", received_at: str = "") -> int:
    """Read a PDF and store its text and stock calls. The same file is stored once."""
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    old = con.execute("SELECT id FROM reports WHERE sha256=?", (sha,)).fetchone()
    if old:
        return old[0]
    note, calls, broker = "", [], ""
    try:
        pages = extract.run("pdf", path, first=parse.MORNING_PAGES)
        if None in pages and not parse.is_morning(pages[:parse.MORNING_PAGES], file_name):
            pages = extract.run("pdf", path)
    except extract.Unreadable as e:
        pages, note = [], f"Could not be read: {e}"
    total, pages = len(pages), [p for p in pages if p is not None]
    morning = parse.is_morning(pages, file_name)
    if pages and sum(len(p.strip()) for p in pages) < 200:
        note = "This PDF has almost no text. It is probably a scan, which the app can't read yet."
    elif pages:
        broker, calls = _read(pages, file_name, symbols, morning)
    kind, sector, view = ("morning", "", "") if morning else \
        parse.about(pages, file_name, calls, symbols) if pages and not note else ("other", "", "")
    received_at = received_at or datetime.now(IST).isoformat()
    title = re.sub(r"\s+", " ", re.sub(r"[_+]+", " ", Path(file_name).stem)).strip()
    with dbm.lock:
        rid = con.execute("""INSERT INTO reports(sha256, path, file_name, title, broker, report_date, pages, source, link, received_at, note, kind, sector, sector_view)
                             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (sha, str(path), file_name, title, broker, parse.report_date(pages, file_name, received_at), total, source, link,
                           received_at, note, kind, sector, view)).lastrowid
        con.executemany("INSERT INTO report_pages VALUES (?,?,?)", [(rid, i, t) for i, t in enumerate(pages, 1)])
        _name_companies(con, rid, pages, symbols)
        _add_calls(con, rid, calls, symbols)
        _own_words(con, rid, pages, kind)
        con.commit()
    dbm.audit(con, "reports", "report read", f"{source}: {len(pages)} pages, {len(calls)} stock calls")
    return rid


def _read(pages, file_name, symbols, morning: bool):
    """(broker, calls). Morning notes give no stock calls: their lists would bury the real recommendations."""
    return (parse.find_broker(pages, file_name), []) if morning else parse.find_calls(pages, file_name, symbols)


def _own_words(con, rid: int, pages, kind: str):
    """Show the report's own key sentences at once, until the AI has written something better."""
    points = lines.key_lines(pages, n=4 if kind == "morning" else 2, morning=kind == "morning")
    con.execute("UPDATE reports SET short=?, detail=? WHERE id=? AND model=''",
                (" ".join(points[:2]), json.dumps({"points": points}, ensure_ascii=False), rid))
    alone = con.execute("SELECT COUNT(*) FROM report_calls WHERE report_id=?", (rid,)).fetchone()[0] == 1
    for c in con.execute("SELECT id, company, page, position FROM report_calls WHERE report_id=? AND model=''", (rid,)).fetchall():
        part = pages[:6] if alone else [summary.source_text(pages, c["page"], c["position"])]
        con.execute("UPDATE report_calls SET short=? WHERE id=?", (" ".join(lines.key_lines(part, c["company"])), c["id"]))


def _add_calls(con, rid, calls, symbols):
    for c in calls:
        con.execute("""INSERT INTO report_calls(report_id, symbol, company, rating, broker, price, target, upside, upside_from, page, position, model)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (rid, c.symbol, symbols.directory.get(c.symbol, c.company), c.rating, c.broker,
                                                           c.price, c.target, c.upside, c.upside_from, c.page, c.position, "table" if c.table else ""))


def _name_companies(con, rid, pages, symbols):
    con.executemany("INSERT OR IGNORE INTO report_stocks(report_id, symbol, company, mentions) VALUES (?,?,?,?)",
                    [(rid, s, symbols.directory.get(s, n), k) for s, n, k in parse.companies_named(pages, symbols)])


def sort_older(con, symbols) -> int:
    """Read stored reports again after the rules improve. Once per RULES_VERSION; written summaries are kept when the call is the same."""
    if dbm.get_setting(con, "report_rules") == RULES_VERSION:
        return 0
    todo = con.execute("SELECT id, file_name, received_at, kind FROM reports WHERE id IN (SELECT report_id FROM report_pages)").fetchall()
    for r in todo:
        pages = [x[0] for x in con.execute("SELECT text FROM report_pages WHERE report_id=? ORDER BY page", (r["id"],))]
        if sum(len(p.strip()) for p in pages) < 200:
            continue
        morning = parse.is_morning(pages, r["file_name"])
        if morning:
            pages = pages[:parse.MORNING_PAGES]
        broker, calls = _read(pages, r["file_name"], symbols, morning)
        kind, sector, view = ("morning", "", "") if morning else parse.about(pages, r["file_name"], calls, symbols)
        written = {(c["symbol"], c["rating"], c["price"], c["target"]): c for c in
                   con.execute("SELECT * FROM report_calls WHERE report_id=? AND model NOT IN ('', 'failed', 'table')", (r["id"],)).fetchall()}
        with dbm.lock:
            con.execute("UPDATE reports SET kind=?, sector=?, sector_view=?, broker=?, report_date=? WHERE id=?",
                        (kind, sector, view, broker, parse.report_date(pages, r["file_name"], r["received_at"]), r["id"]))
            con.execute("UPDATE reports SET model='', short='', detail='{}' WHERE id=? AND (model='failed' OR kind<>?)", (r["id"], r["kind"]))
            con.execute("DELETE FROM report_stocks WHERE report_id=? AND (why='' OR ?)", (r["id"], morning))
            if morning:
                con.execute("DELETE FROM report_pages WHERE report_id=? AND page>?", (r["id"], parse.MORNING_PAGES))
            con.execute("DELETE FROM report_calls WHERE report_id=?", (r["id"],))
            _add_calls(con, r["id"], calls, symbols)
            for (sym, rating, price, target), c in written.items():
                con.execute("""UPDATE report_calls SET short=?, detail=?, model=? WHERE report_id=? AND symbol=? AND rating=?
                               AND price IS ? AND target IS ?""", (c["short"], c["detail"], c["model"], r["id"], sym, rating, price, target))
            _name_companies(con, r["id"], pages, symbols)
            _own_words(con, r["id"], pages, kind)
            con.commit()
    dbm.set_setting(con, "report_rules", RULES_VERSION)
    return len(todo)


REPORTS = """SELECT id, title, broker, report_date, received_at, pages, source, link, note, kind, sector, sector_view, short, detail, model,
                    (SELECT COUNT(*) FROM report_calls c WHERE c.report_id=r.id) AS calls FROM reports r"""
CALLS = """SELECT c.*, r.title, r.report_date, r.received_at, r.source, r.link, r.pages, r.file_name, r.kind AS report_kind,
                  CASE WHEN length(r.report_date)=10 THEN r.report_date ELSE substr(r.received_at, 1, 10) END AS day,
                  EXISTS(SELECT 1 FROM holdings h WHERE h.symbol=c.symbol) AS held,
                  EXISTS(SELECT 1 FROM watchlist_members w WHERE w.symbol=c.symbol) AS watched
           FROM report_calls c JOIN reports r ON r.id=c.report_id"""


def _shape(row) -> dict:
    d = dict(row)
    d["detail"] = json.loads(d["detail"] or "{}")
    d["direction"] = parse.stance(d["rating"], d["upside"])
    return d


def listing(con) -> dict:
    calls = [_shape(r) for r in con.execute(CALLS + """
        WHERE c.model != 'table' OR c.id = (SELECT MAX(x.id) FROM report_calls x WHERE x.model='table' AND x.symbol=c.symbol AND x.broker=c.broker)
        ORDER BY substr(r.received_at, 1, 10) DESC, c.model='table', day DESC, r.received_at DESC, c.report_id DESC, c.page, c.position LIMIT 1000""")]
    for c in calls:
        c.pop("detail")
    papers = [dict(r) for r in con.execute(REPORTS + " ORDER BY received_at DESC, id DESC LIMIT 300")]
    for p in papers:
        p.pop("detail")
    files = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM attachments GROUP BY status")}
    problems = [dict(r) for r in con.execute("""SELECT channel, kind, name, link, status, error FROM attachments
                 WHERE status IN ('failed','too_large') ORDER BY posted_at DESC LIMIT 20""")]
    once: dict[tuple, dict] = {}                          # a broker's own report and its morning note often carry the same call
    for c in calls:
        key = (c["symbol"], c["broker"] or c["report_id"], c["rating"], c["target"], c["day"])
        if key not in once or (c["report_kind"] == "stock" and once[key]["report_kind"] != "stock"):
            once[key] = c
    shown = {c["id"] for c in once.values()}
    return {"calls": [c for c in calls if c["id"] in shown], "reports": papers, "sectors": _sectors(con, calls, papers), "files": files, "problems": problems}


def _stocks_of(con, report_id: int, calls) -> list[dict]:
    """Stocks a report recommends or names: recommendations first, then those the summary singles out, then by mentions."""
    rated = {c["symbol"]: c for c in calls if c["report_id"] == report_id}
    out = []
    for r in con.execute("""SELECT s.*, EXISTS(SELECT 1 FROM holdings h WHERE h.symbol=s.symbol) AS held,
                             EXISTS(SELECT 1 FROM watchlist_members w WHERE w.symbol=s.symbol) AS watched
                             FROM report_stocks s WHERE report_id=? ORDER BY mentions DESC""", (report_id,)):
        out.append({k: r[k] for k in ("symbol", "company", "mentions", "why", "held", "watched")} | {"call": rated.pop(r["symbol"], None)})
    out += [{k: c[k] for k in ("symbol", "company", "held", "watched")} | {"mentions": 1, "why": "", "call": c} for c in rated.values()]
    return sorted(out, key=lambda s: (s["call"] is None, not s["why"], -s["mentions"]))


def _sectors(con, calls, papers) -> list[dict]:
    """One entry per sector, newest first, with its reports and the stocks to watch from them."""
    groups: dict[str, dict] = {}
    for p in papers:
        if p["sector"]:
            groups.setdefault(p["sector"], {"name": p["sector"], "reports": [], "stocks": {}})["reports"].append(p)
    for g in groups.values():
        for p in g["reports"]:
            for s in _stocks_of(con, p["id"], calls):
                if p["kind"] == "stock" and not s["call"]:
                    continue                              # a one-stock report names others only in passing
                if s["call"] or s["why"] or s["mentions"] >= 2:       # a single passing mention is not a reason to watch it
                    g["stocks"].setdefault(s["symbol"], s | {"report_id": p["id"]})
        g["stocks"] = sorted(g["stocks"].values(), key=lambda s: (s["call"] is None, not s["why"], -s["mentions"]))[:12]
    return list(groups.values())


def one_report(con, report_id: int) -> dict | None:
    r = con.execute(REPORTS + " WHERE id=?", (report_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["detail"] = json.loads(d["detail"])
    calls = [_shape(c) for c in con.execute(CALLS + " WHERE c.report_id=?", (report_id,))]
    d["stocks"] = _stocks_of(con, report_id, calls)
    return d


def calls_on(con, symbol: str) -> list[dict]:
    return [_shape(r) for r in con.execute(CALLS + " WHERE c.symbol=? ORDER BY r.received_at DESC LIMIT 30", (symbol,))]


def one_call(con, call_id: int) -> dict | None:
    r = con.execute(CALLS + " WHERE c.id=?", (call_id,)).fetchone()
    return _shape(r) if r else None


def next_report(con) -> int | None:
    r = con.execute("""SELECT id FROM reports WHERE model='' AND note='' AND (kind IN ('morning', 'sector')
                       OR (kind='stock' AND NOT EXISTS(SELECT 1 FROM report_calls c WHERE c.report_id=reports.id)))
                       ORDER BY kind<>'morning', kind<>'sector', received_at DESC LIMIT 1""").fetchone()
    return r[0] if r else None


def next_job(con):
    """What to summarise next: stock calls with reasons (the owner's stocks first), then morning and sector reports.
    Other reports show their own key sentences, and are summarised when the owner opens them."""
    call = next_call(con)
    rep = None if call else next_report(con)
    return (summarise, call) if call else (summarise_report, rep) if rep else None


def waiting(con, kind: str, item: int) -> bool:
    """Is this call or report still without an AI summary?"""
    return bool(con.execute(f"SELECT 1 FROM {'report_calls' if kind == 'call' else 'reports'} WHERE id=? AND model=''", (item,)).fetchone())


def summarise_report(con, report_id: int, provider):
    r = con.execute("SELECT title, kind, short, detail FROM reports WHERE id=?", (report_id,)).fetchone()
    pages = [x[0] for x in con.execute("SELECT text FROM report_pages WHERE report_id=? ORDER BY page LIMIT 6", (report_id,))]
    text = "\n".join(pages)
    top = pages[0][:500] + "\n" if pages and r["kind"] == "morning" else ""        # a morning note lists its topics at the top
    named = {s: n for s, n in con.execute("SELECT symbol, company FROM report_stocks WHERE report_id=?", (report_id,))}
    model = getattr(provider, "model", provider.name)
    try:
        short, detail = summary.write_report(provider, r["title"], text, named, top + (lines.for_ai(pages) or text[:3200]))
    except Exception as e:
        short, detail, model = "", {"checks": [f"The summary could not be written ({e.__class__.__name__})."]}, "failed"
    with dbm.lock:
        for sym, why in detail.pop("watch", {}).items():
            con.execute("UPDATE report_stocks SET why=? WHERE report_id=? AND symbol=?", (why, report_id, sym))
        detail["points"] = json.loads(r["detail"] or "{}").get("points", [])
        con.execute("UPDATE reports SET short=?, detail=?, model=? WHERE id=?", (short or r["short"], json.dumps(detail, ensure_ascii=False), model, report_id))
        con.commit()


def next_call(con) -> int | None:
    """The next summary to write: the owner's stocks first, then the newest report."""
    r = con.execute("""SELECT c.id FROM report_calls c JOIN reports r ON r.id=c.report_id WHERE c.model='' ORDER BY
                       EXISTS(SELECT 1 FROM holdings h WHERE h.symbol=c.symbol) DESC,
                       EXISTS(SELECT 1 FROM watchlist_members w WHERE w.symbol=c.symbol) DESC, r.received_at DESC, c.id LIMIT 1""").fetchone()
    return r[0] if r else None


def summarise(con, call_id: int, provider):
    c = con.execute("SELECT * FROM report_calls WHERE id=?", (call_id,)).fetchone()
    pages = [r[0] for r in con.execute("SELECT text FROM report_pages WHERE report_id=? ORDER BY page", (c["report_id"],))]
    alone = con.execute("SELECT COUNT(*) FROM report_calls WHERE report_id=?", (c["report_id"],)).fetchone()[0] == 1
    model = getattr(provider, "model", provider.name)
    try:
        part = pages[:6] if alone else [summary.source_text(pages, c["page"], c["position"])]
        text = "\n".join(part)
        short, detail = summary.write(provider, c["company"], text, lines.for_ai(part, c["company"]) or text[:3200])
    except Exception as e:                                            # never retried in a loop; the figures stay
        short, detail, model = "", {"checks": [f"The summary could not be written ({e.__class__.__name__})."]}, "failed"
    with dbm.lock:
        con.execute("UPDATE report_calls SET short=?, detail=?, model=? WHERE id=?",
                    (short or c["short"], json.dumps(detail, ensure_ascii=False), model, call_id))
        con.commit()


# ---------------------------------------------------------------- images become news text
IMAGE_MARK = "[Text read from the image]"


def _image_body(text: str) -> str:
    found = [re.sub(r"\s+", " ", x).strip() for x in text.split("\n")]
    return "\n".join(x for x in found if len(re.findall(r"[A-Za-z]", x)) >= 3 or extract.MISSING in x)[:4000]


def keep_image(con, att_id: int, path: Path):
    """Remember which file belongs to a post, so the story can show the picture."""
    with dbm.lock:
        con.execute("UPDATE attachments SET file=?, reader=? WHERE id=?", (path.name, images.READER, att_id)); con.commit()


def image_path(con, data: Path, att_id: int) -> Path | None:
    r = con.execute("SELECT file FROM attachments WHERE id=? AND kind='image'", (att_id,)).fetchone()
    home = (folder(data) / "images").resolve()
    p = (home / r["file"]).resolve() if r and r["file"] else None
    return p if p and p.parent == home and p.suffix in (".jpg", ".png") and p.is_file() else None


def link_images(con, data: Path) -> int:
    """Match pictures downloaded before file names were kept, by their exact size. Anything doubtful stays unmatched."""
    todo = con.execute("SELECT id, size FROM attachments WHERE kind='image' AND file='' AND status IN ('done','no_text')").fetchall()
    sizes: dict[int, list[str]] = {}
    for p in (folder(data) / "images").glob("*.*") if todo else ():
        sizes.setdefault(p.stat().st_size, []).append(p.name)
    posts: dict[int, int] = {}
    for r in todo:
        posts[r["size"]] = posts.get(r["size"], 0) + 1
    sure = [(sizes[r["size"]][0], r["id"]) for r in todo if len(sizes.get(r["size"], [])) == 1 and posts[r["size"]] == 1]
    with dbm.lock:
        con.executemany("UPDATE attachments SET file=? WHERE id=?", sure); con.commit()
    return len(sure)


def next_reread(con):
    """A stored picture that was read by older rules."""
    return con.execute("SELECT * FROM attachments WHERE kind='image' AND file<>'' AND reader<? ORDER BY posted_at DESC LIMIT 1", (images.READER,)).fetchone()


def reread_image(con, att, text: str) -> bool:
    """Put better text and a better headline into the stored post."""
    body = _image_body(text)
    row = con.execute("SELECT id, headline, body, symbol FROM news_items WHERE uid=?",
                      (f"telegram:{att['channel']}:{att['message_id']}",)).fetchone()
    with dbm.lock:
        if row and body and IMAGE_MARK in row["body"]:
            caption = row["body"].split(IMAGE_MARK)[0]
            head = row["headline"] if caption.strip() else images.headline(body) or row["headline"]
            new = f"{caption}{IMAGE_MARK}\n{body}"
            con.execute("INSERT INTO news_fts(news_fts, rowid, headline, body, symbol) VALUES ('delete',?,?,?,?)", tuple(row))
            con.execute("UPDATE news_items SET headline=?, body=? WHERE id=?", (head, new, row["id"]))
            con.execute("INSERT INTO news_fts(rowid, headline, body, symbol) VALUES (?,?,?,?)", (row["id"], head, new, row["symbol"]))
        con.execute("UPDATE attachments SET reader=? WHERE id=?", (images.READER, att["id"])); con.commit()
    return bool(row)


def image_news(con, att, text: str) -> Item | None:
    """A news item for a picture without a caption. With a caption, the text is added to the stored post instead."""
    body = _image_body(text)
    source, sid = f"telegram:{att['channel']}", str(att["message_id"])
    row = con.execute("SELECT id, headline, body, symbol FROM news_items WHERE uid=?", (f"{source}:{sid}",)).fetchone()
    if row:
        if IMAGE_MARK not in row["body"]:
            new = f"{row['body']}\n\n{IMAGE_MARK}\n{body}"
            with dbm.lock:                                            # the search index is kept by hand on updates
                con.execute("INSERT INTO news_fts(news_fts, rowid, headline, body, symbol) VALUES ('delete',?,?,?,?)", tuple(row))
                con.execute("UPDATE news_items SET body=?, category='image' WHERE id=?", (new, row["id"]))
                con.execute("INSERT INTO news_fts(rowid, headline, body, symbol) VALUES (?,?,?,?)",
                            (row["id"], row["headline"], new, row["symbol"]))
                con.commit()
        return None
    head = images.headline(body)
    if not head:
        return None
    return Item(source=source, source_id=sid, time_ist=datetime.fromisoformat(att["posted_at"]), headline=head[:300],
                text=f"{IMAGE_MARK}\n{body}", link=att["link"], category="image", extra={"is_mock": False, "via": "account"})
