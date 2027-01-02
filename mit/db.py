"""SQLite access and numbered migrations (mit/migrations/NNN_name.sql)."""
from __future__ import annotations

import contextlib
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
_lock = threading.RLock()


def connect(path: Path | str) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def migrate(con: sqlite3.Connection, path: Path | str | None = None) -> list[str]:
    """Apply migrations not applied yet. Backs up an existing database file first."""
    con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    done = {r[0] for r in con.execute("SELECT name FROM schema_migrations")}
    todo = sorted(p for p in MIGRATIONS.glob("*.sql") if re.match(r"\d{3}_", p.name) and p.name not in done)
    if todo and done and path and Path(path).exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        # a plain file copy would miss recent rows, which live in the -wal file
        with contextlib.closing(sqlite3.connect(str(Path(path).with_name(Path(path).stem + f".backup-{stamp}.db")))) as b:
            con.backup(b)
    applied = []
    for p in todo:
        with _lock:
            con.executescript(p.read_text(encoding="utf-8"))
            con.execute("INSERT INTO schema_migrations VALUES (?, datetime('now'))", (p.name,))
            con.commit()
        applied.append(p.name)
    return applied


def open_db(path: Path | str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = connect(path)
    migrate(con, path)
    return con


def audit(con: sqlite3.Connection, component: str, action: str, detail: str = ""):
    with _lock:
        con.execute("INSERT INTO audit_log(component, action, detail) VALUES (?,?,?)",
                    (component, action, detail[:500]))
        con.commit()


def get_setting(con, key: str, default: str = "") -> str:
    r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_setting(con, key: str, value: str):
    with _lock:
        con.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value))
        con.commit()


lock = _lock
