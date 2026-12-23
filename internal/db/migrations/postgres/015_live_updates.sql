-- +goose Up
-- From an edit on Wikivoyage to a request for new vectors. docs/live-updates.md
-- explains the flow. The Go pipeline writes these tables, and the Python worker
-- reads article_sources and sets article_changes.searchable_at.

-- The newest state of each article that changed since the live updates began. The
-- worker makes places and passages match it. article_versions is what they match now.
CREATE TABLE article_sources (
    page_id BIGINT PRIMARY KEY,
    title TEXT NOT NULL,
    namespace INTEGER NOT NULL,
    model TEXT NOT NULL,
    revision_id BIGINT NOT NULL,
    revised_at TIMESTAMPTZ NOT NULL,
    wikitext TEXT NOT NULL,             -- empty for a deleted page
    deleted BOOLEAN NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_article_sources_title ON article_sources(title);

-- One row for each change upstream. The key makes a repeated message do nothing.
CREATE TABLE article_changes (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    change_key TEXT NOT NULL UNIQUE,    -- "rev:<id>" or "log:<id>"
    page_id BIGINT NOT NULL,
    revision_id BIGINT NOT NULL,        -- what the page was at afterwards
    title TEXT NOT NULL,
    bytes_changed BIGINT NULL,
    section TEXT NULL,
    note TEXT NULL,                     -- cleaned: internal/pipeline/note.go
    edited_at TIMESTAMPTZ NOT NULL,
    read_at TIMESTAMPTZ NOT NULL,       -- by our reader
    stored_at TIMESTAMPTZ NOT NULL,
    searchable_at TIMESTAMPTZ NULL,
    measured_at TIMESTAMPTZ NULL        -- when its delays went into the metrics
);

CREATE INDEX idx_article_changes_newest ON article_changes(edited_at DESC, id DESC);
CREATE INDEX idx_article_changes_waiting ON article_changes(page_id) WHERE searchable_at IS NULL;
CREATE INDEX idx_article_changes_unmeasured ON article_changes(id)
    WHERE searchable_at IS NOT NULL AND measured_at IS NULL;

-- Messages that belong to a transaction. The relay sends them to Kafka after the
-- commit, so there is never one without the other.
CREATE TABLE outbox (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    topic TEXT NOT NULL,
    key TEXT NOT NULL,
    payload BYTEA NOT NULL,
    headers JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    sent_at TIMESTAMPTZ NULL
);

CREATE INDEX idx_outbox_unsent ON outbox(id) WHERE sent_at IS NULL;
CREATE INDEX idx_outbox_sent ON outbox(sent_at) WHERE sent_at IS NOT NULL;

-- +goose Down
DROP TABLE outbox;
DROP TABLE article_changes;
DROP TABLE article_sources;
