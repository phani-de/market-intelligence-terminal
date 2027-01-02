-- Read-only Zerodha Kite data: holdings next to what the owner typed, prices and daily history.
ALTER TABLE holdings ADD COLUMN source TEXT NOT NULL DEFAULT 'manual';   -- manual | kite (added by the Zerodha import)
ALTER TABLE holdings ADD COLUMN kite_qty REAL;                           -- Zerodha's figures never overwrite typed ones
ALTER TABLE holdings ADD COLUMN kite_avg REAL;
ALTER TABLE holdings ADD COLUMN kite_note TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS price_last (
    symbol TEXT PRIMARY KEY,          -- NSE symbol, or an index name such as NIFTY 50
    price REAL NOT NULL,
    prev_close REAL,
    volume INTEGER,
    traded_at TEXT NOT NULL,          -- when the exchange last traded it, IST
    m15 REAL,                         -- move in percent over the last 15 minutes of that session
    h1 REAL,
    is_mock INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS price_days (
    symbol TEXT NOT NULL,
    day TEXT NOT NULL,
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
    volume INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, day)
) WITHOUT ROWID;
