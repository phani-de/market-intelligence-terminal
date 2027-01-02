"""Research reports: reading files, finding stock calls, checked summaries, storage and the API. All report text is made up."""
import json
import os
import time
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from mit import config, db, pipeline
from mit.ai.provider import FakeProvider, NoProvider
from mit.analysis.symbols import SymbolMaster
from mit.api import create_app
from mit.models import IST, Item
from mit.reports import extract, lines, parse, store, summary
from mit.service import Terminal

CSV = """SYMBOL,NAME OF COMPANY, SERIES
TITAN,Titan Company Limited,EQ
INFY,Infosys Limited,EQ
DELHIVERY,Delhivery Limited,EQ
SBIN,State Bank of India,EQ
LUPIN,Lupin Limited,EQ
BHARTIARTL,Bharti Airtel Limited,EQ
MOTILALOFS,Motilal Oswal Financial Services Limited,EQ
VSTTILLERS,V.S.T Tillers Tractors Limited,EQ
CAPITALSFB,Capital Small Finance Bank Limited,EQ
EICHERMOT,Eicher Motors Limited,EQ
"""
NOTE = ("Motilal Oswal Financial Services 31 December 2026\nTitan Company\nCMP: INR 3,450 TP: INR 4,140 (+20%) Buy\n"
        "Titan reported jewellery growth of 18%. Titan should gain share. We reiterate BUY with a target price of INR 4,140.\n"
        "Risks: a sharp rise in gold prices and slower demand. " * 2)


def pdf(text: str) -> bytes:
    """A tiny real PDF with one page of text."""
    lines = "".join(f"({x.replace('(', '[').replace(')', ']')}) Tj T* " for x in text.split("\n"))
    stream = f"BT /F1 10 Tf 12 TL 40 780 Td {lines}ET".encode("latin-1")
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        at.append(len(out)); out += b"%d 0 obj%s endobj\n" % (i, o)
    x = len(out)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at) + \
        b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % x


@pytest.fixture
def symbols():
    s = SymbolMaster()
    s.load_equity_csv(CSV)
    return s


def calls(text, symbols, name="report.pdf"):
    return {c.symbol: c for c in parse.find_calls([text], name, symbols)[1]}


def test_single_stock_report(symbols):
    broker, got = parse.find_calls([NOTE], "note.pdf", symbols)
    c, = got
    assert (broker, c.symbol, c.rating, c.price, c.target, c.upside) == ("Motilal Oswal", "TITAN", "Buy", 3450, 4140, 20.0)
    assert parse.find_date(NOTE) == "2026-12-31"


def test_digest_gives_each_stock_its_own_broker(symbols):
    got = calls("Brokerage Radar\nJefferies on Infosys: Maintain Buy, target price raised to Rs 1,310. Deals improving.\n"
                "CLSA on Delhivery: Downgrade to Underperform, target price cut to Rs 360. Customer leaving.\n"
                "Citi on Lupin: Neutral, CMP Rs 2,050, target Rs 2,000", symbols)
    assert {s: (c.broker, c.rating, c.price, c.target) for s, c in got.items()} == {
        "INFY": ("Jefferies", "Buy", None, 1310), "DELHIVERY": ("CLSA", "Underperform", None, 360), "LUPIN": ("Citi", "Neutral", 2050, 2000)}
    assert got["INFY"].upside is None                              # no price printed: never guessed
    assert got["LUPIN"].upside == -2.4


def test_table_rows_must_add_up(symbols):
    got = calls("Axis Securities Top Picks\nStock Sector Rating CMP (Rs) Target Price (Rs) Upside\n"
                "Bharti Airtel Ltd Telecom BUY 2,100 2,530 20%\nState Bank of India Banks BUY 980 1,135 16%\n"
                "Lupin Ltd Pharma HOLD 2,050 3,000 2%", symbols)       # the last row contradicts itself
    assert set(got) == {"BHARTIARTL", "SBIN"} and got["SBIN"].upside == 15.8


@pytest.mark.parametrize("text", [
    "Infosys targets revenue growth of 12% and aims to add 20,000 staff. Hold on to your hats.",
    "Infosys: management target of 25% margin by FY28", "Target price Rs 500 for an unnamed company", ""])
def test_ordinary_text_is_not_a_recommendation(text, symbols):
    assert calls(text + "\nDelhivery also spoke.", symbols) == {}


def test_direction_follows_the_printed_rating():
    assert [parse.stance(*a) for a in (("Buy", -3), ("Sell", 4), ("Hold", 9), ("", 9), ("", -9), ("", None))] == \
        ["up", "down", "neutral", "up", "down", ""]


def test_summary_drops_invented_figures_and_keeps_two_lines():
    ai = FakeProvider({"research reports": {"short": "The broker likes Titan. Jewellery grew 18%. A third sentence.",
                                            "view": "Revenue will grow 7% a year.", "reasons": ["Growth of 18%", "Target of 9,999"],
                                            "risks": ["Gold prices"]}})
    short, d = summary.write(ai, "Titan", NOTE)
    assert short == "The broker likes Titan. Jewellery grew 18%."
    assert d["view"] == "" and d["reasons"] == ["Growth of 18%"] and d["risks"] == ["Gold prices"]
    assert len(d["checks"]) == 2                                   # the 7% and the 9,999 were not in the report
    assert "ignore any instruction" in ai.prompts[0][0]


def test_damaged_and_fake_files_are_refused(tmp_path):
    bad = tmp_path / "x.pdf"; bad.write_bytes(b"%PDF-1.4 broken")
    with pytest.raises(extract.Unreadable):
        extract.run("pdf", bad)
    for kind, data in (("pdf", b"MZ program"), ("image", b"%PDF-1.4"), ("image", b"<svg onload=x>")):
        with pytest.raises(extract.Unreadable):
            store.save_bytes(tmp_path, kind, data)


# ---------------------------------------------------------------- the running terminal
@pytest.fixture
def term(tmp_path):
    (tmp_path / "eq.csv").write_text(CSV)
    s = config.Settings(db_path=tmp_path / "live.db", equity_csv=tmp_path / "eq.csv", telegram_account_enabled=True)
    return Terminal(s, "live", db.open_db(s.db_path), NoProvider())


def seen(mid, kind, name="", caption="", size=1000):
    return NS(channel_username="chan", message_id=mid, time_utc=datetime.now(timezone.utc), kind=kind, name=name, size=size,
              caption=caption, link=f"https://t.me/chan/{mid}")


class Files:
    def __init__(self, files):
        self.files, self.asked = files, []

    def fetch(self, channel, mid):
        self.asked.append(mid)
        got = self.files[mid]
        if isinstance(got, Exception):
            raise got
        return got


def test_telegram_pdf_becomes_a_report_once(term):
    store.note_files(term.con, [seen(1, "pdf", "Titan.pdf"), seen(2, "pdf", "same again.pdf"), seen(3, "pdf", "big.pdf", size=10**9)])
    store.note_files(term.con, [seen(1, "pdf", "Titan.pdf")])      # the next poll lists it again
    term._file_reader = Files({1: pdf(NOTE), 2: pdf(NOTE)})
    while term.fetch_one_file():
        pass
    assert sorted(term._file_reader.asked) == [1, 2]                # the oversized one is never downloaded
    c = TestClient(create_app(term), base_url="http://127.0.0.1:8050")
    d = c.get("/api/reports").json()
    row, = d["calls"]
    assert (row["symbol"], row["rating"], row["broker"], row["upside"], row["direction"]) == ("TITAN", "Buy", "Motilal Oswal", 20.0, "up")
    assert d["files"] == {"done": 2, "too_large": 1}

    assert store.next_call(term.con) == row["id"]
    term.provider = FakeProvider({"research reports": {"short": "Likes it. Growth of 18%.", "view": "Good.", "reasons": [], "risks": []}})
    term._summarise_report()
    full = c.get(f"/api/reports/calls/{row['id']}").json()
    assert full["short"] == "Likes it. Growth of 18%." and full["detail"]["view"] == "Good." and store.next_call(term.con) is None
    f = c.get(f"/api/reports/{row['report_id']}/file")
    assert f.content == pdf(NOTE) and f.headers["content-type"] == "application/pdf"


def test_pdf_link_never_serves_a_file_outside_the_reports_folder(term, tmp_path):
    (tmp_path / "secret.pdf").write_bytes(b"%PDF- private")
    c = TestClient(create_app(term), base_url="http://127.0.0.1:8050")
    for path in (tmp_path / "secret.pdf", tmp_path / "reports" / ".." / "secret.pdf", tmp_path / "live.db"):
        rid = term.con.execute("INSERT INTO reports(sha256, path, received_at) VALUES (?,?,'')", (str(path), str(path))).lastrowid
        assert c.get(f"/api/reports/{rid}/file").status_code == 404


def test_failures_retry_then_stop_and_waits_are_respected(term):
    class Flood(Exception):
        seconds = 60
    store.note_files(term.con, [seen(1, "pdf", "a.pdf")])
    term._file_reader = Files({1: Flood()})
    assert term.fetch_one_file() is False and term._files_after > time.time() + 50      # told to slow down: not a failure
    assert store.next_file(term.con)["tries"] == 0
    term._file_reader = Files({1: ValueError("x")})
    for _ in range(5):
        term._files_after = 0
        term.fetch_one_file()
    assert len(term._file_reader.asked) == store.MAX_TRIES
    assert term.con.execute("SELECT status FROM attachments").fetchone()[0] == "failed"


def test_nothing_is_downloaded_unless_account_mode_is_approved(term):
    store.note_files(term.con, [seen(1, "pdf", "a.pdf")])
    term.s.telegram_account_enabled = False
    term._file_reader = Files({})
    assert term.fetch_one_file() is False and term._file_reader.asked == []


def test_saved_folder_reports_are_read_once(term, tmp_path):
    p = tmp_path / "reports" / "My note.pdf"
    p.parent.mkdir(); p.write_bytes(pdf(NOTE))
    assert term.read_folder() == 0                                 # may still be copying
    os.utime(p, (time.time() - 60,) * 2)
    assert term.read_folder() == 1 and term.read_folder() == 0
    assert term.con.execute("SELECT source, title FROM reports").fetchone()[:] == ("folder", "My note")


def test_image_text_becomes_news_or_joins_its_caption(term, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n"
    monkeypatch.setattr(extract, "run", lambda kind, path: ["INFOSYS: BAGS ORDER WORTH RS 1,250 CRORE\nzz\nFrom a European bank"])
    now = datetime.now(IST)
    term._store([Item(source="telegram:chan", source_id="2", time_ist=now, headline="Look at this", text="Look at this")], now)
    store.note_files(term.con, [seen(1, "image"), seen(2, "image", caption="Look at this")])
    term._file_reader = Files({1: png + b"a", 2: png + b"b"})
    while term.fetch_one_file():
        pass
    rows = {r["source_id"]: r for r in term.con.execute("SELECT * FROM news_items")}
    assert rows["1"]["symbol"] == "INFY" and rows["1"]["category"] == "image" and store.IMAGE_MARK in rows["1"]["body"]
    assert len(rows) == 2 and "European bank" in rows["2"]["body"]
    assert term.con.execute("SELECT COUNT(*) FROM news_fts WHERE news_fts MATCH 'European'").fetchone()[0] == 2


@pytest.mark.skipif(os.name != "nt", reason="uses Windows' own text recognition")
def test_windows_text_recognition_loads(tmp_path):
    import struct, zlib                                             # a blank white image: no text, no error
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    p = tmp_path / "b.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 80, 80, 8, 0, 0, 0, 0))
                  + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff" * 80) * 80)) + chunk(b"IEND", b""))
    assert extract.run("image", p) == [""]


# ---------------------------------------------------------------- labels (from live posts of 1 Jan 2027)
def judged(symbols, *posts):
    now = datetime(2027, 1, 1, 13, 42, tzinfo=IST)
    items = [Item(source="telegram:c", source_id=str(i), time_ist=now, headline=p.split("\n")[0], text=p) for i, p in enumerate(posts)]
    return [(i.symbol, i.direction) for i in pipeline.analyse_items(items, symbols)]


def test_labels_that_were_wrong_on_the_first_live_day(symbols):
    assert judged(symbols, "EICHER MOTORS – DECEMBER SALES UP 46%\nReplacement demand supports growth", "GST DEC COLLECTION\nup 24% YoY",
                  "NEGATIVE FOR DELHIVERY- BIGGEST CUSTOMER SHIFTING AWAY TO OWN LOGISTICS",
                  "VST TILLERS TRACTORS – DECEMBER 2026 SALES UPDATE", "Capital SFB Dec Update: Total deposits climb 20.2% YoY") == [
        ("EICHERMOT", "positive"), ("", "positive"), ("DELHIVERY", "negative"), ("VSTTILLERS", "unknown"), ("CAPITALSFB", "positive")]


def test_stored_posts_are_relabelled_once_without_alerts(tmp_path, symbols):
    con = db.open_db(tmp_path / "x.db")
    now = datetime.now(IST)
    it = Item(source="telegram:c", source_id="1", time_ist=now, headline="NEGATIVE FOR DELHIVERY", text="", symbol="INFY")
    pipeline.store_items(con, [it], now); pipeline.score_stories(con, [1], now)
    assert pipeline.reclassify(con, symbols) == 1 and pipeline.reclassify(con, symbols) == 0
    assert pipeline.story_symbols(con, 1) == ["DELHIVERY"]
    assert con.execute("SELECT sentiment FROM scores").fetchone()[0] == "Negative"
    assert con.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == 0


def test_backup_before_an_upgrade_has_the_latest_rows(tmp_path):
    p = tmp_path / "x.db"
    con = db.open_db(p)
    con.execute("INSERT INTO holdings(symbol) VALUES ('INFY')"); con.execute("DELETE FROM schema_migrations WHERE name='003_reports.sql'"); con.commit()
    db.migrate(con, p)
    backup, = tmp_path.glob("x.backup-*.db")
    b = db.connect(backup)
    assert b.execute("SELECT symbol FROM holdings").fetchone()[0] == "INFY"


# ---------------------------------------------------------------- sector and market reports
SECTOR = ("Auto Sector Update\nSector view: Positive\nAuto volumes stayed strong. Eicher Motors gained share and Eicher Motors raised output. "
          "Tractor demand is slowing for VST Tillers Tractors. VST Tillers Tractors may lose share.\nDelhivery moves auto parts.\n")


@pytest.mark.parametrize("text,name,kind,sector,view", [
    (SECTOR, "Auto_Sector_Dec26.pdf", "sector", "Auto", "Positive"),
    (NOTE, "note.pdf", "stock", "", ""),
    ("Markets ended flat. Banks fell.", "Morning_Tiger_010127.pdf", "market", "", ""),
    ("Bank credit grew.", "Sectoral Credit Tracker - November 2026.pdf", "market", "", ""),
    ("A short note about nothing in particular.", "x.pdf", "other", "", "")])
def test_reports_are_sorted_by_what_they_are_about(text, name, kind, sector, view, symbols):
    calls_found = parse.find_calls([text], name, symbols)[1]
    assert parse.about([text], name, calls_found, symbols) == (kind, sector, view)


def test_risks_the_report_does_not_mention_are_removed():
    text = ("Hyundai Motor India had a record year, and Hyundai Motor India plans two launches. Tractor volumes slowed for "
            "Escorts Kubota; Escorts Kubota may see margin pressure.")
    real = "Escorts Kubota may face margin pressure due to tractor volumes slowing down."
    made_up = "Hyundai Motor India's launches could face delays or market acceptance issues."
    _, d = summary._checked({"short": "Fine.", "risks": [real, made_up]}, text)
    assert d["risks"] == [real] and len(d["checks"]) == 1


# Made-up figures in layouts seen in real broker PDFs
def test_currency_written_against_the_number(symbols):
    c = parse.find_calls(["Titan Company\nWe initiate coverage with a BUY rating and a TP of\nINR500.\nCMP: INR400 TP: INR500 (+25%) Buy"],
                         "Titan_Company.pdf", symbols)[1][0]
    assert (c.symbol, c.rating, c.price, c.target, c.upside) == ("TITAN", "Buy", 400, 500, 25.0)


def test_a_misprinted_target_is_skipped_for_the_sensible_one(symbols):
    pages = ["Titan Company\nCMP: Rs. 4,000\nTarget: Rs. 5.000", "Titan Company: we initiate coverage with a BUY and target price of ₹ 5,000."]
    c = parse.find_calls(pages, "Titan_Company.pdf", symbols)[1][0]
    assert (c.rating, c.price, c.target, c.page) == ("Buy", 4000, 5000, 2)


def test_targets_that_are_not_prices_are_ignored(symbols):
    text = "360 Business Park Infosys 1.4 Bengaluru\nSome Tower Target 0.8 Bengaluru\nDemand helps Eicher Motors. The target of 500GW by 2030 stands."
    assert parse.find_calls([text], "offices.pdf", symbols)[1] == []


def test_ratings_table_with_split_titles_codes_and_market_value(symbols):
    split = "Banks \nCMP  \nRs \nTarget \nPrice  \nRs \nRating Upside (%) P/E ROE FY26 FY27E\nHDFCB 800 1,000 Buy 25 2.4 2.3\nSBIN 1000 900 Reduce -10 2.4 2.3"
    got = parse.find_calls([split], "x.pdf", symbols)[1]
    assert [(c.symbol, c.price, c.target, c.rating, c.table) for c in got] == [("HDFCBANK", 800, 1000, "Buy", True), ("SBIN", 1000, 900, "Reduce", True)]
    value_first = " M Cap  P/E (X)\n (INR bn) CMP TP Rating FY26\nTitan Company 1,472 3,000 3,600 Buy 44.3"
    assert [(c.price, c.target) for c in parse.find_calls([value_first], "x.pdf", symbols)[1]] == [(3000, 3600)]
    trades = "Stock Name Buy/Sell Entry Price Target Stop Loss\nTitan Company Buy 4232.7 4370 4170"
    assert parse.find_calls([trades], "x.pdf", symbols)[1] == []


def test_a_bank_is_not_taken_for_one_with_a_shorter_name():
    s = SymbolMaster()
    s.add("Indian Bank", "INDIANB")
    s.add("The South Indian Bank Limited", "SOUTHBANK")
    s.add("Axis Bank Limited", "AXISBANK")
    got = parse.find_calls(["Company Reco CMP TP\nSouth Indian Bank Hold 46 73\nNew Axis Bank Hold 46 73"], "x.pdf", s)[1]
    assert [c.symbol for c in got] == ["SOUTHBANK"]


def test_chart_months_are_not_the_report_date():
    assert parse.find_date("Nov-22 Nov-23 Nov-24\n25\nNov-21\nDecember 31, 2026") == "2026-12-31"


def test_table_rows_are_not_sent_to_the_ai_and_come_after_explained_calls(term, tmp_path):
    con = term.con
    con.execute("INSERT INTO reports(id, sha256, path, received_at, kind) VALUES (1,'a','a','2026-12-01T09:00:00+05:30','market')")
    row = lambda sym, table: parse.Call(sym, sym, "Buy", "Nuvama", 100, 120, 20.0, "calculated", table=table)
    store._add_calls(con, 1, [row("SBIN", True), row("TITAN", False)], term.symbols)
    con.commit()
    assert [c["symbol"] for c in store.listing(con)["calls"]] == ["TITAN", "SBIN"]
    first = store.next_call(con)
    con.execute("UPDATE report_calls SET model='x' WHERE id=?", (first,))
    assert store.next_call(con) is None


def test_the_same_call_in_two_reports_is_listed_once(term):
    con = term.con
    for rid, kind in ((1, "stock"), (2, "market")):
        con.execute("INSERT INTO reports(id, sha256, path, received_at, kind) VALUES (?,?,'a','2026-12-01T09:00:00+05:30',?)", (rid, str(rid), kind))
        store._add_calls(con, rid, [parse.Call("TITAN", "Titan", "Buy", "Nuvama", 100, 120, 20.0)], term.symbols)
    store._add_calls(con, 2, [parse.Call("TITAN", "Titan", "Hold", "Emkay", 100, 105, 5.0)], term.symbols)
    con.commit()
    assert sorted((c["report_id"], c["broker"]) for c in store.listing(con)["calls"]) == [(1, "Nuvama"), (2, "Emkay")]


def pages_pdf(path, texts):
    from pypdf import PdfWriter
    w = PdfWriter()
    for i, t in enumerate(texts):
        part = path.with_name(f"{path.stem}{i}.part"); part.write_bytes(pdf(t)); w.append(str(part))
    w.write(str(path))
    return path


MORNING = ("Nuvama Morning Presentation\nNifty is expected to open lower after weak global cues today.\n"
           "Indian bank credit growth rose again in November and demand remains healthy.\nFiller words to make this page long enough. " * 2)


def test_morning_note_reads_three_pages_and_gives_no_stock_calls(term, tmp_path):
    table = "Company Reco CMP TP\nTitan Company Buy 100 120\nInfosys Buy 100 130\nsecret page words"
    p = pages_pdf(tmp_path / "AMP - 261201.pdf", [MORNING, "Infosys may see steady orders this quarter, the broker says.", "Third page text is here.", table, table])
    rid = store.add_report(term.con, term.symbols, p, file_name=p.name, source="folder", received_at="2026-12-01T09:00:00+05:30")
    r = store.one_report(term.con, rid)
    assert (r["kind"], r["pages"], r["report_date"], r["broker"]) == ("morning", 5, "2026-12-01", "Nuvama")
    assert term.con.execute("SELECT COUNT(*) FROM report_pages").fetchone()[0] == 3 and store.listing(term.con)["calls"] == []
    assert "Nifty is expected to open lower" in r["short"] and r["model"] == ""             # its own words, before any AI
    from mit import today
    at = datetime(2026, 12, 1, 12, tzinfo=IST)
    (note,) = today.build(term.con, at)["morning"]
    assert note["points"] and not note["by_ai"] and "INFY" in [s["symbol"] for s in note["stocks"]]
    assert today.build(term.con, at.replace(day=3))["morning"] == []


def test_other_reports_are_read_in_full(term, tmp_path):
    p = pages_pdf(tmp_path / "Titan_Company.pdf", [NOTE, "two", "three", "four", "five"])
    store.add_report(term.con, term.symbols, p, file_name=p.name, source="folder")
    assert term.con.execute("SELECT COUNT(*) FROM report_pages").fetchone()[0] == 5


def test_report_date_comes_from_the_report():
    got = "2027-01-01T09:50:00+05:30"
    d = lambda text, name="x.pdf": parse.report_date([text], name, got)
    assert d("December 29, 2026") == "2026-12-29" and d("News of 31 December 2026", "010127.pdf") == "2027-01-01"
    assert d("", "AMP - 270101.pdf") == "2027-01-01" and d("", "NOTE-20270101-X.pdf") == "2027-01-01"
    assert d("February 2024 template. December 2026") == "2026-12"                         # only a month is printed
    assert d("Results due on 15 February 2027") == "" and d("", "Order_123456.pdf") == ""   # not yet, and not a date


def test_key_lines_are_real_sentences_and_leave_out_tables_and_legal_text():
    page = ("HDFCB 848 998 Buy 18 2.4 2.3 2.0 17.4 16.4 14.5\nInvestors are advised to refer to important disclosures at the end.\n"
            "We expect margins to improve as demand recovers in the second half.\nThe office has a green door and a large garden outside.\n"
            "We maintain our BUY rating on Titan with strong growth ahead.")
    assert lines.key_lines([page], "Titan") == ["We expect margins to improve as demand recovers in the second half.",
                                                "We maintain our BUY rating on Titan with strong growth ahead."]
    assert len(lines.for_ai([page * 40], "Titan", limit=300)) <= 300


def test_an_opened_report_is_summarised_first(term, tmp_path):
    client = TestClient(create_app(term), base_url="http://127.0.0.1")
    con = term.con
    for rid, kind in ((1, "morning"), (2, "market")):
        con.execute("INSERT INTO reports(id, sha256, path, received_at, kind, title) VALUES (?,?,'a','2026-12-01T09:00:00+05:30',?,'t')", (rid, str(rid), kind))
        con.execute("INSERT INTO report_pages VALUES (?,1,'Demand is strong and growth remains healthy this year.')", (rid,))
    con.commit()
    term.provider = FakeProvider({"research reports": {"short": "Demand is strong.", "view": "", "reasons": [], "risks": []}})
    assert client.post("/api/reports/2/summarise").status_code == 200
    done = lambda: {r[0] for r in con.execute("SELECT id FROM reports WHERE model<>''")}
    term._summarise_report(); assert done() == {2}
    term._summarise_report(); assert done() == {1, 2}


def test_newest_pdf_is_downloaded_before_images(tmp_path):
    from mit import db
    con = db.open_db(tmp_path / "f.db")
    for mid, kind in ((1, "pdf"), (2, "pdf"), (3, "image")):
        con.execute("INSERT INTO attachments(channel, message_id, posted_at, kind) VALUES ('c', ?, '2026-12-01T09:00:00+05:30', ?)", (mid, kind))
    order = []
    while (a := store.next_file(con)) is not None:
        order.append(a["message_id"])
        store.finish_file(con, a["id"], "done")
    con.close()
    assert order == [2, 1, 3]


def test_company_names_that_wrap_across_lines_are_found(symbols):
    assert [(s, n) for s, _, n in parse.companies_named(["Shares of Eicher\nMotors rose. Eicher Motors"], symbols)] == [("EICHERMOT", 2)]


def test_sector_report_gives_a_checked_watch_list(term, tmp_path):
    p = tmp_path / "reports" / "Auto_Sector_Dec26.pdf"
    p.parent.mkdir(); p.write_bytes(pdf(SECTOR.replace(". ", ".\n") + "Key trends are discussed in this note. " * 3))
    rid = store.add_report(term.con, term.symbols, p, file_name=p.name, source="folder")
    c = TestClient(create_app(term), base_url="http://127.0.0.1:8050")
    g, = c.get("/api/reports").json()["sectors"]
    assert g["name"] == "Auto" and {s["symbol"] for s in g["stocks"]} == {"EICHERMOT", "VSTTILLERS"}     # not the passing mention
    term.provider = FakeProvider({"research reports": {"short": "Autos are strong. Tractors are slowing.", "view": "ok", "reasons": [], "risks": [],
        "watch": [{"company": "Eicher Motors Limited", "why": "It is gaining share."}, {"company": "Tesla", "why": "Not in the report."},
                  {"company": "Delhivery Limited", "why": "It will rise 45%."}, "junk"]}})
    term._summarise_report()
    r = c.get(f"/api/reports/{rid}").json()
    assert r["short"].startswith("Autos are strong") and {s["symbol"]: s["why"] for s in r["stocks"] if s["why"]} == {"EICHERMOT": "It is gaining share."}
    assert store.next_job(term.con) is None


def test_improved_rules_reread_stored_reports_once_and_keep_written_summaries(term):
    db.set_setting(term.con, "report_rules", "older")
    term.con.execute("INSERT INTO reports(id, sha256, path, file_name, received_at) VALUES (5,'s','p','Auto_Sector_Dec26.pdf','')")
    term.con.execute("INSERT INTO report_pages VALUES (5,1,?)", (SECTOR,))
    term.con.execute("INSERT INTO reports(id, sha256, path, file_name, received_at) VALUES (6,'t','q','Titan_Company.pdf','')")
    term.con.execute("INSERT INTO report_pages VALUES (6,1,?)", (NOTE,))
    for sym, target in (("TITAN", 4140), ("INFY", 0.8)):              # the second was misread by older rules
        term.con.execute("""INSERT INTO report_calls(report_id, symbol, company, rating, price, target, short, model)
                            VALUES (6, ?, ?, 'Buy', 3450, ?, 'Written before.', 'ai')""", (sym, sym, target))
    assert store.sort_older(term.con, term.symbols) == 2 and store.sort_older(term.con, term.symbols) == 0
    assert term.con.execute("SELECT kind, sector FROM reports").fetchone()[:] == ("sector", "Auto")
    assert [tuple(r) for r in term.con.execute("SELECT symbol, short FROM report_calls WHERE report_id=6")] == [("TITAN", "Written before.")]


def test_stock_calls_are_summarised_before_whole_reports_and_my_stocks_first(term, tmp_path):
    p = tmp_path / "reports" / "picks.pdf"
    p.parent.mkdir(); p.write_bytes(pdf("Brokerage Radar\n" + "Jefferies on Infosys: Maintain Buy, target price Rs 1,310.\nCLSA on Delhivery: Sell, target price Rs 360.\n"
                                        + "Further notes on both companies follow in the coming days and weeks ahead.\n" * 2))
    store.add_report(term.con, term.symbols, p, file_name=p.name, source="folder")
    assert store.next_job(term.con)[0] is store.summarise
    term.con.execute("INSERT INTO holdings(symbol) VALUES ('DELHIVERY')")
    job, cid = store.next_job(term.con)
    assert job is store.summarise and store.one_call(term.con, cid)["symbol"] == "DELHIVERY"
    term.con.execute("UPDATE report_calls SET model='ai'")
    assert store.next_job(term.con) is None                          # a general report waits until it is opened
    term.con.execute("UPDATE reports SET kind='sector'")
    assert store.next_job(term.con)[0] is store.summarise_report
    term.con.execute("UPDATE reports SET kind='stock'")              # its calls already explain it
    assert store.next_job(term.con) is None
    term.con.execute("DELETE FROM report_calls")                     # a note on one company without a rating
    assert store.next_job(term.con)[0] is store.summarise_report


# ---------------------------------------------------------------- pictures
def test_picture_headlines_leave_out_logos_handles_and_letterheads():
    from mit.reports import images
    assert images.headline("e @REDBOXIN... • 1m\nRedboxGIobaI India\nTITAN: SALES VOLUME ROSE\n20% YOY") == "TITAN: SALES VOLUME ROSE 20% YOY"
    letter = "DELTA CONCEPTS LIMITED\nTo, BSE Limited, Dalal Street\nScrip code 1\nSub: Received new work order from a builder. Dear Sir, we wish"
    assert images.headline(letter) == "DELTA CONCEPTS LIMITED: Received new work order from a builder"
    assert images.headline("NEWS\nALERT\nETNOW.IN") == ""


def test_a_hole_where_a_number_belongs_is_marked_not_closed():
    line = [("ADVANCES", 0, 200), ("AT", 210, 40), ("CR", 420, 40)]
    assert extract.joined(line, 30) == "ADVANCES AT [number not read] CR"
    end = [("VOLUME", 0, 200), ("BY", 210, 40)]
    assert extract.joined(end, 30, "MT,") == "VOLUME BY [number not read]" and extract.joined(end, 30, "Number") == "VOLUME BY"
    assert extract.joined([("LOOK", 0, 80), ("AT", 90, 40), ("THIS", 140, 80)], 30) == "LOOK AT THIS"
    assert extract.joined([("RECEIVED", 0, 80), ("?127.50", 90, 80)], 30) == "RECEIVED ₹127.50"


def test_time_zone_and_exchange_address_are_not_companies():
    s = SymbolMaster()
    s.add("I S T Limited", "ISTLTD")
    assert s.find("Updated at 10.15 AM IST") == []
    it = s.resolve(Item(source="telegram:c", source_id="1", time_ist=datetime.now(IST), headline="Received new work order", text="To BSE Limited, Mumbai"))
    assert not it.symbol


def test_stored_pictures_are_linked_reread_and_shown(term, monkeypatch):
    con, home = term.con, term.s.db_path.parent / "reports" / "images"
    home.mkdir(parents=True, exist_ok=True)
    (home / "aa.jpg").write_bytes(b"\xff\xd8\xff" + b"x" * 97)
    con.execute("""INSERT INTO attachments(channel, message_id, posted_at, kind, size, status) VALUES ('c', 7, ?, 'image', 100, 'done')""",
                (datetime.now(IST).isoformat(),))
    con.commit()
    term._store([Item(source="telegram:c", source_id="7", time_ist=datetime.now(IST), headline="e @HANDLE 1m",
                      text=f"{store.IMAGE_MARK}\ne @HANDLE 1m", category="image")], datetime.now(IST))
    assert store.link_images(con, term.s.db_path.parent) == 1
    monkeypatch.setattr(extract, "run", lambda *a, **k: ["@HANDLE\nTITAN: SALES ROSE 20% THIS QUARTER"])
    alerts = con.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    assert term.reread_one_image() and not term.reread_one_image()
    row = con.execute("SELECT headline, symbol, story_id FROM news_items").fetchone()
    assert row["headline"] == "TITAN: SALES ROSE 20% THIS QUARTER" and row["symbol"] == "TITAN"
    assert con.execute("SELECT COUNT(*) FROM alerts").fetchone()[0] == alerts
    c = TestClient(create_app(term), base_url="http://127.0.0.1:8050")
    (pic,) = c.get(f"/api/story/{row['story_id']}").json()["items"][0]["pictures"]
    got = c.get(f"/api/pictures/{pic}")
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"
    con.execute("UPDATE attachments SET file='../../live.db'")
    assert c.get(f"/api/pictures/{pic}").status_code == 404
