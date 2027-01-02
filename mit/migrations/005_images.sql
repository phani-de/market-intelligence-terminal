-- Show the picture beside its story, and read stored pictures again when reading improves.
ALTER TABLE attachments ADD COLUMN file TEXT NOT NULL DEFAULT '';        -- name inside data/reports/images
ALTER TABLE attachments ADD COLUMN reader INTEGER NOT NULL DEFAULT 0;    -- version of the reading rules used
