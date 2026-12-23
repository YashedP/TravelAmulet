-- +goose Up
-- Passages with text that speaks to a language model instead of to a traveller. Anyone can
-- edit Wikivoyage, so search leaves these out. docs/answering.md explains the scanner; the
-- Python loader in ai/ writes this table.
CREATE TABLE passage_flags (
    passage_id UUID PRIMARY KEY REFERENCES passages(id) ON DELETE CASCADE,
    reasons TEXT[] NOT NULL CHECK (cardinality(reasons) > 0),
    scanner_version INTEGER NOT NULL,
    flagged_at TIMESTAMPTZ(0) NOT NULL
);

-- +goose Down
DROP TABLE passage_flags;
