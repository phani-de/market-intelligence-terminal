-- What a report is about (one stock, a sector, the market), its own summary, and the companies it names.
ALTER TABLE reports ADD COLUMN kind TEXT NOT NULL DEFAULT '';        -- stock | sector | market | list | other
ALTER TABLE reports ADD COLUMN sector TEXT NOT NULL DEFAULT '';
ALTER TABLE reports ADD COLUMN sector_view TEXT NOT NULL DEFAULT ''; -- as printed; empty means not stated
ALTER TABLE reports ADD COLUMN short TEXT NOT NULL DEFAULT '';
ALTER TABLE reports ADD COLUMN detail TEXT NOT NULL DEFAULT '{}';
ALTER TABLE reports ADD COLUMN model TEXT NOT NULL DEFAULT '';       -- empty until the local AI has written the summary
CREATE TABLE IF NOT EXISTS report_stocks (
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    company TEXT NOT NULL,
    mentions INTEGER NOT NULL,
    why TEXT NOT NULL DEFAULT '',                                    -- from the summary: why it is worth watching
    PRIMARY KEY (report_id, symbol)
);
