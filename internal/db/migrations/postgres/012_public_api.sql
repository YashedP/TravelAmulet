-- +goose Up
-- What the public API needs for the website: a page address for each place, the
-- limits on asking, the answers, and the saved trips. docs/public-api.md explains it.

-- Unaccent turns "Tromsø" into "Tromso". It is a trusted extension: the owner of the
-- database can create it. The lock keeps two servers that start together from racing.
SELECT pg_advisory_xact_lock(hashtext('create extension unaccent'));
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;

CREATE FUNCTION slug_of(title TEXT) RETURNS TEXT LANGUAGE sql STABLE AS $$
    SELECT trim(BOTH '-' FROM regexp_replace(
        lower(public.unaccent(regexp_replace(title, '[''’‘ʻʼ`]', '', 'g'))),
        '[^a-z0-9]+', '-', 'g'))
$$;

ALTER TABLE places ADD COLUMN slug TEXT;

-- The oldest page gets the plain slug. "featured" is a route.
UPDATE places p
SET slug = CASE WHEN s.turn = 1 AND s.slug NOT IN ('', 'featured') THEN s.slug
                ELSE concat_ws('-', nullif(s.slug, ''), p.page_id) END
FROM (
    SELECT id, slug_of(title) AS slug,
           row_number() OVER (PARTITION BY slug_of(title) ORDER BY page_id) AS turn
    FROM places
) s
WHERE s.id = p.id;

ALTER TABLE places ALTER COLUMN slug SET NOT NULL;
CREATE UNIQUE INDEX idx_places_slug ON places(slug);

-- The loader does not know about slugs. A slug is given once and never changes, so
-- links survive when Wikivoyage renames an article.
-- +goose StatementBegin
CREATE FUNCTION give_place_slug() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.slug IS NULL THEN
        NEW.slug := slug_of(NEW.title);
        IF NEW.slug IN ('', 'featured')
           OR EXISTS (SELECT 1 FROM places p WHERE p.slug = NEW.slug AND p.id <> NEW.id) THEN
            NEW.slug := concat_ws('-', nullif(NEW.slug, ''), NEW.page_id);
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER places_give_slug BEFORE INSERT ON places
FOR EACH ROW EXECUTE FUNCTION give_place_slug();

-- "Recently changed" reads the newest first.
CREATE INDEX idx_article_versions_recent ON article_versions(revised_at DESC, revision_id DESC);

-- One row per visitor who asked lately. The visitor is a keyed hash of an address.
-- Every copy of the API counts here, by this server's clock, so the time has fractions.
CREATE TABLE ask_rate_limits (
    visitor BYTEA PRIMARY KEY,
    busy_until TIMESTAMPTZ NOT NULL     -- when the whole allowance is free again
);

CREATE INDEX idx_ask_rate_limits_busy_until ON ask_rate_limits(busy_until);

-- Written answers for each visitor and UTC day.
CREATE TABLE visitor_answers (
    day DATE NOT NULL,
    visitor BYTEA NOT NULL,
    written INTEGER NOT NULL,
    PRIMARY KEY (day, visitor)
);

-- Every finished answer, for reloads and shared links. The cache is the same rows.
CREATE TABLE answers (
    id TEXT PRIMARY KEY,
    question_key BYTEA NOT NULL,        -- hash of the normalised question
    cacheable BOOLEAN NOT NULL,         -- complete, and written by the model
    prompt_version TEXT NULL,
    model TEXT NULL,
    index_version BIGINT NULL,
    body JSON NOT NULL,                 -- JSON and not JSONB: it keeps the text as it was sent
    created_at TIMESTAMPTZ(0) NOT NULL,
    expires_at TIMESTAMPTZ(0) NOT NULL
);

CREATE INDEX idx_answers_cache ON answers(question_key, created_at DESC) WHERE cacheable;
CREATE INDEX idx_answers_expires_at ON answers(expires_at);

-- A trip owns a copy of its answer, so nothing that happens to the answer, the
-- passages, or the advisories changes it.
CREATE TABLE trips (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    answer_id TEXT NOT NULL,            -- not a foreign key: answers expire
    name TEXT NULL,
    summary JSON NOT NULL,              -- what the list shows, so it need not read the answers
    answer JSON NOT NULL,
    prompt_version TEXT NULL,
    model TEXT NULL,
    index_version BIGINT NULL,
    saved_at TIMESTAMPTZ(0) NOT NULL,
    deleted_at TIMESTAMPTZ(0) NULL,     -- for Undo; the cleanup removes the row soon after
    UNIQUE (user_id, answer_id)
);

CREATE INDEX idx_trips_user_saved ON trips(user_id, saved_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX idx_trips_deleted_at ON trips(deleted_at) WHERE deleted_at IS NOT NULL;

-- +goose Down
DROP TABLE trips;
DROP TABLE answers;
DROP TABLE visitor_answers;
DROP TABLE ask_rate_limits;
DROP INDEX idx_article_versions_recent;
DROP TRIGGER places_give_slug ON places;
DROP FUNCTION give_place_slug();
ALTER TABLE places DROP COLUMN slug;
DROP FUNCTION slug_of(TEXT);
