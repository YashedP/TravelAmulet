-- +goose Up
-- Word search weighs a word by how rare it is and reads that from the statistics,
-- which list 1,000 words by default: 10 for each unit of this setting. A longer list
-- tells rare words apart, so search reads fewer passages. Collecting it takes seconds.
ALTER TABLE passages ALTER COLUMN search_text SET STATISTICS 300;
ANALYZE passages (search_text);

-- +goose Down
ALTER TABLE passages ALTER COLUMN search_text SET STATISTICS -1;
