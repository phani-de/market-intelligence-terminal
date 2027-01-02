-- Images and PDFs from authorised channels, and the stock calls found in research reports.
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY,
    channel TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    posted_at TEXT NOT NULL,         -- ISO, IST
    kind TEXT NOT NULL,              -- pdf | image
    name TEXT DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    caption TEXT DEFAULT '',
    link TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'waiting',   -- waiting | done | no_text | too_large | gone | failed
    tries INTEGER NOT NULL DEFAULT 0,
    error TEXT DEFAULT '',
    UNIQUE (channel, message_id)
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,              -- inside data/reports
    file_name TEXT DEFAULT '',
    title TEXT DEFAULT '',
    broker TEXT DEFAULT '',
    report_date TEXT DEFAULT '',     -- printed in the report, if found
    pages INTEGER NOT NULL DEFAULT 0,
    source TEXT DEFAULT '',          -- telegram:<channel> | folder
    link TEXT DEFAULT '',
    received_at TEXT NOT NULL,
    note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS report_pages (
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    page INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (report_id, page)
);
CREATE TABLE IF NOT EXISTS report_calls (
    id INTEGER PRIMARY KEY,
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    symbol TEXT DEFAULT '',
    company TEXT NOT NULL,
    rating TEXT DEFAULT '',          -- as printed; empty means not stated
    broker TEXT DEFAULT '',
    price REAL,                      -- price printed in the report
    target REAL,
    upside REAL,                     -- percent; negative means downside
    upside_from TEXT DEFAULT '',     -- calculated | printed
    page INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0,
    short TEXT DEFAULT '',
    detail TEXT DEFAULT '{}',        -- JSON: view, reasons, risks, checks
    model TEXT DEFAULT ''            -- empty until the local AI has written the summary
);
CREATE INDEX IF NOT EXISTS ix_report_calls ON report_calls(report_id);
