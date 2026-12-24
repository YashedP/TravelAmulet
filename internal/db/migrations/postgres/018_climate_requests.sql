-- +goose Up
-- Places whose climate somebody asked for and nobody has read yet. The AI service reads them in
-- the background, so an answer never waits for the weather source. docs/tools.md explains it.
CREATE TABLE climate_requests (
    place_id TEXT PRIMARY KEY REFERENCES places(id) ON DELETE CASCADE,
    requested_at TIMESTAMPTZ NOT NULL,
    -- Nobody takes the request before this: another copy of the service works on it, or an
    -- attempt failed.
    not_before TIMESTAMPTZ NOT NULL,
    failures INTEGER NOT NULL DEFAULT 0,
    -- Looked at: the place is not one spot on the map. The row stays, so that nobody looks again.
    no_location BOOLEAN NOT NULL DEFAULT FALSE
);

-- +goose Down
DROP TABLE climate_requests;
