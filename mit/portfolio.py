"""Holdings across brokers, stocks outside NSE's list, and adding many stocks at once from pasted text or a CSV file.

Everything stays in the local database. Quantities and prices are never logged or audited.
"""
from __future__ import annotations

import csv
import io
import re

from . import db as dbm

SYMBOL = re.compile(r"[A-Z0-9&\-]{1,20}")
BROKER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 &.\-]{0,39}")
MAX_ROWS = 1000


# ---------------------------------------------------------------- holdings by broker
def holdings(con) -> list[dict]:
    """One entry per stock: every broker's part, the total quantity and the combined average price.

    Shares typed without a broker may be the same ones Zerodha reports, so they count only when nothing else is known.
    """
    parts: dict[str, list[dict]] = {}
    for r in con.execute("SELECT symbol, broker, quantity, avg_price FROM broker_holdings ORDER BY broker"):
        parts.setdefault(r["symbol"], []).append({"broker": r["broker"], "quantity": r["quantity"], "avg_price": r["avg_price"]})
    out = []
    for r in con.execute("SELECT * FROM holdings ORDER BY symbol"):
        mine = parts.get(r["symbol"], [])
        if r["kite_qty"] is not None:
            mine = [{"broker": "Zerodha", "quantity": r["kite_qty"], "avg_price": r["kite_avg"]}, *mine]
        counted = [p for p in mine if p["quantity"]]
        if mine:
            qty = sum(p["quantity"] for p in counted)
            avg = round(sum(p["quantity"] * p["avg_price"] for p in counted) / qty, 4) \
                if counted and all(p["avg_price"] is not None for p in counted) else None
        else:
            qty, avg = r["quantity"], r["avg_price"]
        out.append({"symbol": r["symbol"], "quantity": qty, "avg_price": avg, "notes": r["notes"], "source": r["source"],
                    "kite_note": r["kite_note"], "from_kite": r["kite_qty"] is not None, "parts": mine,
                    "typed": r["quantity"], "typed_counted": not mine,
                    "no_average": [p["broker"] for p in counted if p["avg_price"] is None]})
    return out


def set_broker(con, symbol: str, broker: str, quantity: float, avg_price: float | None, commit: bool = True):
    with dbm.lock:
        con.execute("INSERT OR IGNORE INTO holdings(symbol, source) VALUES (?, 'broker')", (symbol,))
        con.execute("""INSERT INTO broker_holdings(symbol, broker, quantity, avg_price) VALUES (?,?,?,?) ON CONFLICT(symbol, broker)
                       DO UPDATE SET quantity=excluded.quantity, avg_price=excluded.avg_price, updated_at=datetime('now')""",
                    (symbol, broker, quantity, avg_price))
        if commit:
            con.commit()


def drop_broker(con, symbol: str, broker: str, commit: bool = True):
    """Remove one broker's shares. The stock itself goes too if only a broker entry had put it there."""
    with dbm.lock:
        con.execute("DELETE FROM broker_holdings WHERE symbol=? AND broker=?", (symbol, broker))
        con.execute("""DELETE FROM holdings WHERE symbol=? AND kite_qty IS NULL AND quantity IS NULL AND notes='' AND source IN ('broker','kite')
                       AND symbol NOT IN (SELECT symbol FROM broker_holdings)""", (symbol,))
        if commit:
            con.commit()


# ---------------------------------------------------------------- stocks outside NSE's list
def note_extra(con, symbol: str, kite_name: str = "", name: str = ""):
    """Remember Zerodha's name or the company name. An empty value keeps what is stored."""
    with dbm.lock:
        con.execute("""INSERT INTO extra_stocks VALUES (?,?,?) ON CONFLICT(symbol) DO UPDATE SET
                       kite_name=CASE WHEN excluded.kite_name='' THEN kite_name ELSE excluded.kite_name END,
                       name=CASE WHEN excluded.name='' THEN name ELSE excluded.name END""", (symbol, kite_name, name))
        con.commit()


def extras(con) -> dict[str, dict]:
    return {r["symbol"]: dict(r) for r in con.execute("SELECT * FROM extra_stocks")}


# ---------------------------------------------------------------- many stocks at once
COLUMNS = {                                   # best match first
    "isin": [r"isin"],
    "symbol": [r"(trading|nse|stock|scrip)?\s*symbol", r"instrument", r"ticker", r"scrip(\s*code)?", r"nse\s*code"],
    "name": [r"(stock|company|scrip|security|instrument)\s*name", r"name( of (the )?company)?", r"stock", r"company", r"security", r"scrip"],
    "quantity": [r"(total|net|free|available|holding)?\s*(qty|quantity|shares)\.?", r"quantity available", r"(qty|quantity).*", r".*\b(qty|quantity)\b.*", r"units|balance"],
    "avg": [r"(buy|purchase)?\s*(avg|average)\.?\s*(buy|cost|purchase)?\s*(price|cost|rate)?( \(?(rs|inr|₹)\.?\)?)?", r"(buy|purchase|cost) price", r".*\b(avg|average)\b.*"],
}


def guess_columns(header: list[str]) -> dict[str, int]:
    names = [re.sub(r"[\s_]+", " ", h).strip().lower() for h in header]
    out: dict[str, int] = {}
    for field, patterns in COLUMNS.items():
        for p in patterns:
            hit = next((i for i, n in enumerate(names) if i not in out.values() and re.fullmatch(p, n)), None)
            if hit is not None:
                out[field] = hit
                break
    return out


def figure(text: str) -> float | None:
    """A positive number as brokers print it (1,234.50 or ₹ 318), or nothing."""
    t = re.sub(r"^(?:rs\.?|inr|₹)\s*", "", (text or "").strip(), flags=re.I).replace(",", "")
    return float(t) if re.fullmatch(r"\d{1,12}(?:\.\d{1,6})?", t) and float(t) > 0 else None


def _table(text: str) -> list[list[str]]:
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = [x for x in text.split("\n") if x.strip()]
    sep = max("\t,;|", key=lambda c: sum(c in x for x in lines[:40]))
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=sep)]


class Matcher:
    """Works out which stock a line means. Never guesses between similar names: no exact match means no match."""

    def __init__(self, symbols, isin: dict[str, str], known: dict[str, dict]):
        self.symbols, self.isin, self.known = symbols, isin, known

    def find(self, symbol: str = "", name: str = "", isin: str = "") -> tuple[str, str]:
        """(symbol, how): matched | outside (a symbol that is not in NSE's list, perhaps BSE) | '' (not recognised)."""
        isin = isin.strip().upper()
        if isin in self.isin:
            return self.isin[isin], "matched"
        sym = re.sub(r"^(?:NSE|BSE)\s*:\s*", "", symbol.strip().upper())
        base = re.sub(r"-(?:EQ|BE|BZ|SM|ST)$", "", sym)
        if base in self.symbols.directory and not (isin and self.isin and base in self.isin.values()):
            return base, "matched"                       # the list knows this symbol under another ISIN: a different company
        for text in (name, symbol):
            hit = self.symbols.lookup(re.sub(r"\s+", " ", text).strip())
            if hit and not (isin and self.isin and hit in self.isin.values()):
                return hit, "matched"
        if SYMBOL.fullmatch(base) and re.search("[A-Z]", base) and base not in self.symbols.directory:
            return base, "outside"
        return "", ""


def read_holdings(text: str, match: Matcher, columns: dict[str, int] | None = None) -> dict:
    table = _table(text)[:MAX_ROWS + 60]
    if not table:
        return {"header": [], "columns": {}, "rows": [], "problem": "There is nothing to read."}
    best = max(range(min(40, len(table))), key=lambda i: (len(guess_columns(table[i])), -i))       # brokers print titles above the table
    header = table[best]
    cols = guess_columns(header) if columns is None else {k: v for k, v in columns.items() if k in COLUMNS and 0 <= v < len(header)}
    if "quantity" not in cols or not {"isin", "symbol", "name"} & set(cols):
        return {"header": header, "columns": cols, "rows": [], "problem": "Choose which columns hold the stock and the quantity."}
    get = lambda row, k: row[cols[k]] if k in cols and cols[k] < len(row) else ""
    found: dict[str, dict] = {}
    rows = []
    for row in table[best + 1:best + 1 + MAX_ROWS]:
        said = get(row, "symbol") or get(row, "name") or get(row, "isin")
        qty = figure(get(row, "quantity"))
        if not said or re.match(r"(grand |sub ?)?total\b", said, re.I):
            continue
        sym, how = match.find(get(row, "symbol"), get(row, "name"), get(row, "isin"))
        one = {"said": said[:80], "symbol": sym, "how": how, "name": get(row, "name")[:120], "quantity": qty, "avg_price": figure(get(row, "avg"))}
        if qty is None:
            one["how"], one["symbol"] = "no quantity", ""
        elif sym and sym in found:                       # the same stock on two lines: one holding
            a = found[sym]
            total = a["quantity"] + qty
            a["avg_price"] = round((a["quantity"] * a["avg_price"] + qty * one["avg_price"]) / total, 4) if a["avg_price"] and one["avg_price"] else None
            a["quantity"] = total
            continue
        elif sym:
            found[sym] = one
        rows.append(one)
    return {"header": header, "columns": cols, "rows": rows, "problem": "" if rows else "No stocks were found under those columns."}


def read_names(text: str, match: Matcher) -> dict:
    rows, seen = [], set()
    for said in re.split(r"[\n\r,;\t]+", text.lstrip("\ufeff")):
        said = said.strip().strip("\"'")
        if not said or said.lower() in ("symbol", "stock", "name", "###"):
            continue
        sym, how = match.find(said, said)
        if sym and sym in seen:
            continue
        seen.add(sym)
        rows.append({"said": said[:80], "symbol": sym, "how": how, "name": ""})
        if len(rows) >= MAX_ROWS:
            break
    return {"rows": rows, "problem": "" if rows else "There is nothing to read."}


def save_broker(con, broker: str, rows: list[tuple[str, float, float | None]], replace: bool) -> int:
    """Save one broker's stocks. replace: the list is complete, so stocks missing from it were sold. Returns how many went."""
    with dbm.lock:
        gone = [r[0] for r in con.execute("SELECT symbol FROM broker_holdings WHERE broker=?", (broker,))
                if r[0] not in {x[0] for x in rows}] if replace else []
        try:
            for sym, qty, avg in rows:
                set_broker(con, sym, broker, qty, avg, commit=False)
            for sym in gone:
                drop_broker(con, sym, broker, commit=False)
            con.commit()
        except Exception:
            con.rollback()
            raise
    return len(gone)
