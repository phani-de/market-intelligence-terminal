-- Rule scorer output per item, kept apart from the raw item.
CREATE TABLE IF NOT EXISTS item_meta (
    item_id INTEGER PRIMARY KEY REFERENCES news_items(id),
    rule_score INTEGER NOT NULL DEFAULT 0,
    direction TEXT DEFAULT 'unknown',
    event_type TEXT DEFAULT '',
    reasons TEXT DEFAULT '[]'
);
