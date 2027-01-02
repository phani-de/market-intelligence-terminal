-- Shares held at other brokers, and stocks outside NSE's company list.
CREATE TABLE IF NOT EXISTS broker_holdings (
    symbol TEXT NOT NULL,
    broker TEXT NOT NULL COLLATE NOCASE,
    quantity REAL NOT NULL,
    avg_price REAL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (symbol, broker)
);
CREATE TABLE IF NOT EXISTS extra_stocks (
    symbol TEXT PRIMARY KEY,                 -- the app's own symbol
    kite_name TEXT NOT NULL DEFAULT '',      -- how Zerodha names it, for example BSE:ABC
    name TEXT NOT NULL DEFAULT ''            -- company name, used to find its news
);
