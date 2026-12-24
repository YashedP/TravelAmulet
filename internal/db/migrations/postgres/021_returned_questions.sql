-- +goose Up
-- When a visitor last got a question back that we could not answer. One a minute at most, so
-- that failing on purpose does not lift the limit. docs/public-api.md explains it.
ALTER TABLE ask_rate_limits ADD COLUMN returned_at TIMESTAMPTZ;

-- +goose Down
ALTER TABLE ask_rate_limits DROP COLUMN returned_at;
