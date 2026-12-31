-- Market Intelligence Terminal: first schema.
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,              -- nse | bse | telegram_public | telegram_account | mock
    name TEXT NOT NULL,              -- channel username for Telegram
    channel_id INTEGER,              -- numeric Telegram channel id (account mode only)
    authorized INTEGER NOT NULL DEFAULT 0,
    note TEXT DEFAULT '',
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (kind, name)
);

CREATE TABLE IF NOT EXISTS news_items (
    id INTEGER PRIMARY KEY,
    uid TEXT NOT NULL UNIQUE,        -- source:source_id
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    published_at TEXT NOT NULL,      -- ISO, IST, as the source gives it
    fetched_at TEXT NOT NULL,
    headline TEXT NOT NULL,
    body TEXT DEFAULT '',
    link TEXT DEFAULT '',
    category TEXT DEFAULT '',
    company TEXT DEFAULT '',
    symbol TEXT DEFAULT '',
    timestamp_ok INTEGER NOT NULL DEFAULT 1,
    timestamp_note TEXT DEFAULT '',
    is_mock INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL,
    story_id INTEGER REFERENCES stories(id)
);
CREATE INDEX IF NOT EXISTS ix_items_pub ON news_items(published_at);
CREATE INDEX IF NOT EXISTS ix_items_symbol ON news_items(symbol);

CREATE VIRTUAL TABLE IF NOT EXISTS news_fts USING fts5(headline, body, symbol, content='news_items', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS news_ai AFTER INSERT ON news_items BEGIN
    INSERT INTO news_fts(rowid, headline, body, symbol) VALUES (new.id, new.headline, new.body, new.symbol);
END;

CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY,
    first_item_id INTEGER NOT NULL,
    symbol TEXT DEFAULT '',
    event_type TEXT DEFAULT '',
    first_seen TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source_count INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS companies (
    symbol TEXT PRIMARY KEY,
    name TEXT DEFAULT '',
    bse_code TEXT DEFAULT '',
    isin TEXT DEFAULT '',
    sector TEXT DEFAULT '',
    industry TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS item_companies (
    item_id INTEGER NOT NULL REFERENCES news_items(id),
    symbol TEXT NOT NULL,
    method TEXT DEFAULT '',
    confidence REAL DEFAULT 0,
    PRIMARY KEY (item_id, symbol)
);

CREATE TABLE IF NOT EXISTS holdings (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL UNIQUE,
    quantity REAL,
    avg_price REAL,
    notes TEXT DEFAULT '',
    added_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS watchlists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS watchlist_members (
    watchlist_id INTEGER NOT NULL REFERENCES watchlists(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    PRIMARY KEY (watchlist_id, symbol)
);

CREATE TABLE IF NOT EXISTS scores (
    story_id INTEGER PRIMARY KEY REFERENCES stories(id),
    priority TEXT NOT NULL,          -- P1..P4
    importance TEXT NOT NULL,        -- Critical | High | Medium | Low
    sentiment TEXT NOT NULL,         -- Strongly Positive .. Unclear
    reliability TEXT NOT NULL,       -- Officially confirmed | Reported | Unverified | Rumour
    rule_score INTEGER NOT NULL,
    relevance TEXT DEFAULT '',       -- holding | watchlist | market
    reasons TEXT DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY,
    story_id INTEGER NOT NULL REFERENCES stories(id),
    agent TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    report TEXT NOT NULL,            -- JSON
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_analyses_story ON analyses(story_id);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    story_id INTEGER NOT NULL REFERENCES stories(id),
    priority TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    seen INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS research_notes (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    noted_at TEXT NOT NULL,
    kind TEXT NOT NULL,              -- event | finding | reaction
    text TEXT NOT NULL,
    story_id INTEGER,
    source_link TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_notes_symbol ON research_notes(symbol);

CREATE TABLE IF NOT EXISTS source_health (
    source TEXT PRIMARY KEY,
    ok INTEGER NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    error TEXT DEFAULT '',
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL DEFAULT (datetime('now')),
    component TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT DEFAULT ''           -- never secrets, phone numbers, codes or private chat content
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
