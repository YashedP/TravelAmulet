-- +goose Up
-- How far a reader got in a feed outside this system. docs/live-updates.md
-- explains why the place is saved after the messages and never before them.
CREATE TABLE stream_positions (
    stream TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,             -- the feed's own id, sent back as Last-Event-ID
    offsets JSONB NOT NULL,             -- the feed's topic to the last offset read, to notice gaps
    saved_at TIMESTAMPTZ NOT NULL
);

-- +goose Down
DROP TABLE stream_positions;
