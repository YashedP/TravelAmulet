"""Write places and articles to PostgreSQL. Every call is safe to repeat."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import psycopg

from travelamulet_ai.scan import SCANNER_VERSION
from travelamulet_ai.wikivoyage.article import Article
from travelamulet_ai.wikivoyage.places import Location, Place

# For the commands that a person starts and watches. The role in the cluster stops every statement
# after a minute, and an index build takes ten.
NO_TIME_LIMIT = "-c statement_timeout=0"


@dataclass(slots=True)
class Saved:
    """What happened to a batch of articles."""

    added: int = 0
    replaced: int = 0
    unchanged: int = 0
    older_than_database: int = 0
    passages_written: int = 0
    passages_kept: int = 0
    passages_deleted: int = 0

    def __iadd__(self, other: "Saved") -> "Saved":
        for name in self.__slots__:
            setattr(self, name, getattr(self, name) + getattr(other, name))
        return self


def save_places(
    connection: psycopg.Connection, places: Mapping[str, Place], locations: Mapping[str, Location]
) -> int:
    """Insert or update places in one transaction and return how many rows changed.

    A place whose article the database holds at a newer revision is left alone.
    """
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            """CREATE TEMP TABLE new_places (
                id TEXT PRIMARY KEY, page_id BIGINT, title TEXT, url TEXT, kind TEXT,
                status_template TEXT, parent_id TEXT, country TEXT, breadcrumb TEXT,
                revision_id BIGINT
            ) ON COMMIT DROP"""
        )
        with cursor.copy("COPY new_places FROM STDIN") as copy:
            for title, place in places.items():
                at = locations[title]
                copy.write_row(
                    (
                        place.id, place.page_id, place.title, place.url, place.kind,
                        place.status_template, at.parent_id, at.country, at.breadcrumb,
                        place.revision_id,
                    )
                )  # fmt: skip
        cursor.execute(
            """DELETE FROM new_places n USING article_versions v
               WHERE v.place_id = n.id AND v.revision_id > n.revision_id"""
        )
        # The parent comes second: it may be a row this same statement inserts.
        cursor.execute(
            """INSERT INTO places AS p
                   (id, page_id, title, url, kind, status_template, country, breadcrumb)
               SELECT id, page_id, title, url, kind, status_template, country, breadcrumb
               FROM new_places
               ON CONFLICT (id) DO UPDATE SET
                   title = excluded.title, url = excluded.url, kind = excluded.kind,
                   status_template = excluded.status_template, country = excluded.country,
                   breadcrumb = excluded.breadcrumb
               WHERE (p.title, p.url, p.kind, p.status_template, p.country, p.breadcrumb)
                   IS DISTINCT FROM (excluded.title, excluded.url, excluded.kind,
                       excluded.status_template, excluded.country, excluded.breadcrumb)
               RETURNING id"""
        )
        changed = {row[0] for row in cursor}
        cursor.execute(
            """UPDATE places p SET parent_id = parent.id
               FROM new_places n LEFT JOIN places parent ON parent.id = n.parent_id
               WHERE p.id = n.id AND p.parent_id IS DISTINCT FROM parent.id
               RETURNING p.id"""
        )
        changed.update(row[0] for row in cursor)
        return len(changed)


def save_articles(connection: psycopg.Connection, articles: Sequence[Article]) -> Saved:
    """Store a batch in one transaction. Readers see each article's old passages or its new ones.

    The articles' places must exist. A passage whose text did not change keeps its row, and so its
    vectors in every index version.
    """
    saved = Saved()
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            """SELECT p.id, v.revision_id, v.content_hash
               FROM places p LEFT JOIN article_versions v ON v.place_id = p.id
               WHERE p.id = ANY(%s) ORDER BY p.id FOR UPDATE OF p""",
            ([article.place_id for article in articles],),
        )
        stored = {row[0]: row[1:] for row in cursor}

        moved, changed = [], []
        for article in articles:
            revision_id, content_hash = stored[article.place_id]
            if revision_id is not None and revision_id > article.revision_id:
                saved.older_than_database += 1
                continue
            moved.append(article)
            if content_hash == article.content_hash:
                saved.unchanged += 1
            else:
                changed.append(article)
                if revision_id is None:
                    saved.added += 1
                else:
                    saved.replaced += 1

        _save_versions(cursor, moved)
        if changed:
            _replace_passages(cursor, changed, saved)
    return saved


def _save_versions(cursor: psycopg.Cursor, articles: Iterable[Article]) -> None:
    now = datetime.now(UTC)
    articles = list(articles)
    cursor.executemany(
        """INSERT INTO article_versions AS v
               (place_id, revision_id, revised_at, ingested_at, content_hash)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (place_id) DO UPDATE SET
               revision_id = excluded.revision_id, revised_at = excluded.revised_at,
               ingested_at = excluded.ingested_at, content_hash = excluded.content_hash
           WHERE (v.revision_id, v.content_hash)
               IS DISTINCT FROM (excluded.revision_id, excluded.content_hash)""",
        [(a.place_id, a.revision_id, a.revised_at, now, a.content_hash) for a in articles],
    )
    cursor.executemany(
        """UPDATE places SET latitude = %(lat)s, longitude = %(long)s
           WHERE id = %(id)s AND (latitude, longitude)
               IS DISTINCT FROM (%(lat)s::float8, %(long)s::float8)""",
        [{"id": a.place_id, "lat": a.latitude, "long": a.longitude} for a in articles],
    )


def _replace_passages(cursor: psycopg.Cursor, articles: list[Article], saved: Saved) -> None:
    cursor.execute(
        """CREATE TEMP TABLE new_passages (LIKE passages) ON COMMIT DROP;
           ALTER TABLE new_passages DROP COLUMN search_text"""
    )
    with cursor.copy("COPY new_passages FROM STDIN") as copy:
        for article in articles:
            for ordinal, item in enumerate(article.passages):
                passage = item.passage
                copy.write_row(
                    (
                        item.id, article.place_id, article.revision_id, ordinal, article.title,
                        article.breadcrumb, passage.section_path, passage.text,
                        passage.token_count, item.content_hash,
                    )
                )  # fmt: skip
    deleted = cursor.execute(
        """DELETE FROM passages p WHERE p.place_id = ANY(%s)
           AND NOT EXISTS (SELECT 1 FROM new_passages n WHERE n.id = p.id)""",
        ([article.place_id for article in articles],),
    ).rowcount
    # An edit usually moves the passages after it, and only their number changes.
    cursor.execute(
        """UPDATE passages p SET ordinal = n.ordinal FROM new_passages n
           WHERE n.id = p.id AND p.ordinal <> n.ordinal"""
    )
    kept = cursor.execute("DELETE FROM new_passages n USING passages p WHERE p.id = n.id").rowcount
    columns = (
        "id, place_id, revision_id, ordinal, title, breadcrumb, section_path, text, "
        "token_count, content_hash"
    )
    written = cursor.execute(
        f"INSERT INTO passages ({columns}) SELECT {columns} FROM new_passages"  # noqa: S608
    ).rowcount
    # A kept passage has the text it had, and so the flags of the last scan.
    save_flags(cursor, [(p.id, p.flags) for a in articles for p in a.passages if p.flags])
    saved.passages_deleted += deleted
    saved.passages_kept += kept
    saved.passages_written += written


def save_flags(cursor: psycopg.Cursor, flagged: Sequence[tuple[UUID, tuple[str, ...]]]) -> None:
    """Record the passages that search has to leave out."""
    now = datetime.now(UTC)
    cursor.executemany(
        """INSERT INTO passage_flags AS f (passage_id, reasons, scanner_version, flagged_at)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (passage_id) DO UPDATE SET
               reasons = excluded.reasons, scanner_version = excluded.scanner_version,
               flagged_at = excluded.flagged_at
           WHERE (f.reasons, f.scanner_version)
               IS DISTINCT FROM (excluded.reasons, excluded.scanner_version)""",
        [(id_, list(reasons), SCANNER_VERSION, now) for id_, reasons in flagged],
    )
