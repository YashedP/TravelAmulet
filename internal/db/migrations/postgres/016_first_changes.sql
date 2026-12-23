-- +goose Up
-- The list of recent changes now comes from article_changes alone. It begins with
-- the newest articles of the last full load, so that it is not empty at first. For
-- them we know neither a section, nor a note, nor a size.
INSERT INTO article_changes
    (change_key, page_id, revision_id, title, edited_at, read_at, stored_at, searchable_at, measured_at)
SELECT 'rev:' || v.revision_id, p.page_id, v.revision_id, p.title, v.revised_at,
       v.ingested_at, v.ingested_at, v.ingested_at, clock_timestamp()
FROM article_versions v JOIN places p ON p.id = v.place_id
ORDER BY v.revised_at DESC LIMIT 500
ON CONFLICT (change_key) DO NOTHING;

-- +goose Down
SELECT 1;
