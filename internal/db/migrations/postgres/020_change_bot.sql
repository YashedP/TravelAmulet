-- +goose Up
-- Whether a program made the edit. NULL is a change stored before the feed's flag was
-- kept: nobody knows. The next release writes it.
ALTER TABLE article_changes ADD COLUMN bot BOOLEAN;

-- +goose Down
ALTER TABLE article_changes DROP COLUMN bot;
