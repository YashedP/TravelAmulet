-- +goose Up
-- Places, their articles, and the passages search reads. docs/search-data.md
-- explains the model. The Python loader in ai/ writes these tables.

-- pgvector's extension is not "trusted", so only a superuser can create it. A
-- database whose API user is not one needs it created beforehand, and then this
-- does nothing. The lock keeps two servers that start together from racing.
SELECT pg_advisory_xact_lock(hashtext('create extension vector'));
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE TABLE places (
    id TEXT PRIMARY KEY,                -- "wv-" and the page id: the same in every database
    page_id BIGINT NOT NULL UNIQUE,     -- survives a rename; the title does not
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- continent, country, region, city, district, park,
                                        -- itinerary, topic, or other
    status_template TEXT NULL,          -- what kind came from, such as "usablecity"
    parent_id TEXT NULL REFERENCES places(id) ON DELETE SET NULL,
    country TEXT NULL,
    breadcrumb TEXT NOT NULL,           -- "Europe > Greece > Dodecanese > Kalymnos"
    latitude DOUBLE PRECISION NULL,
    longitude DOUBLE PRECISION NULL
);

CREATE INDEX idx_places_parent ON places(parent_id);
CREATE INDEX idx_places_title ON places(title);
CREATE INDEX idx_places_country_kind ON places(country, kind);

-- The one version of each article that its passages were made from.
CREATE TABLE article_versions (
    place_id TEXT PRIMARY KEY REFERENCES places(id) ON DELETE CASCADE,
    revision_id BIGINT NOT NULL,
    revised_at TIMESTAMPTZ(0) NOT NULL,
    ingested_at TIMESTAMPTZ(0) NOT NULL,
    content_hash BYTEA NOT NULL,        -- over the passages, so it also changes with the cleaner
    UNIQUE (place_id, revision_id)
);

CREATE TABLE passages (
    id UUID PRIMARY KEY,                -- made from the page id and content_hash
    place_id TEXT NOT NULL,
    revision_id BIGINT NOT NULL,
    ordinal INTEGER NOT NULL,
    title TEXT NOT NULL,
    breadcrumb TEXT NOT NULL,
    section_path TEXT NOT NULL,         -- "See > Museums"; empty for the lead
    text TEXT NOT NULL,
    token_count INTEGER NOT NULL,
    content_hash BYTEA NOT NULL,        -- over what the model reads: breadcrumb, section, text
    search_text TSVECTOR NOT NULL GENERATED ALWAYS AS (
        setweight(to_tsvector('english'::regconfig, title), 'A') ||
        setweight(to_tsvector('english'::regconfig, section_path), 'B') ||
        setweight(to_tsvector('english'::regconfig, breadcrumb), 'C') ||
        setweight(to_tsvector('english'::regconfig, text), 'D')
    ) STORED,
    -- An unchanged passage moves to the new revision with its article.
    FOREIGN KEY (place_id, revision_id) REFERENCES article_versions(place_id, revision_id)
        ON UPDATE CASCADE ON DELETE CASCADE,
    -- Checked at commit, because an edit can swap two passages.
    UNIQUE (place_id, ordinal) DEFERRABLE INITIALLY DEFERRED
);

CREATE INDEX idx_passages_search_text ON passages USING GIN (search_text);

-- One row per set of vectors. The vectors are in a table of their own,
-- passage_vectors_<id>, which `python -m travelamulet_ai.embed` creates: its
-- column type depends on the model's dimensions.
CREATE TABLE index_versions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    distance TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('building', 'ready', 'active', 'retired')),
    created_at TIMESTAMPTZ(0) NOT NULL
);

-- The active row is the pointer search follows. This index allows one at most;
-- the trigger below keeps it from becoming none.
CREATE UNIQUE INDEX idx_index_versions_one_active ON index_versions(status) WHERE status = 'active';

-- +goose StatementBegin
CREATE FUNCTION require_active_index_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM index_versions WHERE status = 'active') THEN
        RAISE EXCEPTION 'one index version must stay active: activate another in the same transaction'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE CONSTRAINT TRIGGER index_versions_keep_one_active
AFTER UPDATE OR DELETE ON index_versions
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW WHEN (OLD.status = 'active')
EXECUTE FUNCTION require_active_index_version();

-- +goose Down
-- The vector tables reference passages. The extension stays: it belongs to the
-- whole database, and creating it can need rights this user does not have.
-- +goose StatementBegin
DO $$
DECLARE version_id BIGINT;
BEGIN
    FOR version_id IN SELECT id FROM index_versions LOOP
        EXECUTE format('DROP TABLE IF EXISTS %I', 'passage_vectors_' || version_id);
    END LOOP;
END;
$$;
-- +goose StatementEnd

DROP TABLE index_versions;
DROP FUNCTION require_active_index_version();
DROP TABLE passages;
DROP TABLE article_versions;
DROP TABLE places;
