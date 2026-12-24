"""Bring one page's place, passages, and vectors up to date in one transaction."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

import numpy as np
import psycopg
from pgvector import HalfVector
from psycopg import sql
from psycopg.rows import class_row

from travelamulet_ai.corpus import save_articles, save_places
from travelamulet_ai.embedding import Embedder
from travelamulet_ai.index_versions import IndexVersion, list_versions
from travelamulet_ai.updates.outbox import request_refresh
from travelamulet_ai.wikivoyage.article import build_article
from travelamulet_ai.wikivoyage.dump import Page
from travelamulet_ai.wikivoyage.places import (
    Location,
    Place,
    locate,
    normalize_title,
    place_id,
    read_place,
    skip_reason,
)
from travelamulet_ai.wikivoyage.split import TokenCounter, embedding_text

# Versions that search reads, or will. A retired one is completed before it returns.
LIVE = frozenset({"building", "ready", "active"})
# A renamed region changes the breadcrumb of everything below it. Above this many articles it waits
# for the next full load, so that one bad edit to "Europe" does not embed half the guide twice.
MAX_DESCENDANTS = 300
# Two runs of one model on different processors differ in the last digits. This is far more.
SAME_VECTOR = 1e-3

_REDIRECT = re.compile(r"\s*#redirect\s*:?\s*\[\[([^\]|#]*)", re.IGNORECASE)

# Returns the model with a name, or None when this machine does not have it.
FindEmbedder = Callable[[str], Embedder | None]


class ModelMissingError(Exception):
    """Search uses a model that this worker cannot run."""


@dataclass(slots=True)
class Applied:
    outcome: str  # updated, unchanged, removed, or not_a_place
    passages_written: int = 0
    passages_deleted: int = 0
    vectors_written: int = 0
    texts_embedded: int = 0
    children_refreshed: int = 0
    changes_searchable: int = 0


@dataclass(frozen=True, slots=True)
class Source:
    """The newest state of a page, as the Go pipeline stored it."""

    page_id: int
    title: str
    namespace: int
    model: str
    revision_id: int
    revised_at: datetime
    wikitext: str
    deleted: bool
    fetched_at: datetime

    def page(self) -> Page:
        redirect = _REDIRECT.match(self.wikitext)
        return Page(
            page_id=self.page_id,
            title=self.title,
            namespace=self.namespace,
            redirect=normalize_title(redirect[1]) if redirect else None,
            revision_id=self.revision_id,
            revised_at=self.revised_at,
            model=self.model,
            text=self.wikitext,
        )


@dataclass(slots=True)
class _Text:
    """A passage's text for the model, and its id."""

    id: UUID
    text: str


@dataclass(slots=True)
class _Vectors:
    """New vectors for each index version."""

    by_version: dict[int, tuple[IndexVersion, dict[UUID, np.ndarray]]] = field(default_factory=dict)
    # The live versions that were looked at, also those that lacked nothing.
    considered: set[int] = field(default_factory=set)
    embedded: int = 0


def apply_page(
    connection: psycopg.Connection,
    page_id: int,
    find_embedder: FindEmbedder,
    count_tokens: TokenCounter,
    *,
    recompute: bool = False,
) -> Applied:
    """Make the database match the page's newest text. Doing it again changes nothing.

    The model runs before the transaction, which would otherwise hold its locks for seconds. When
    the page changed meanwhile, the work starts again with the newer text. The connection must know
    pgvector's types.
    """
    while True:
        source = _read_source(connection, page_id)
        if source is None:
            # Not edited since the last full load, so the stored passages are right.
            return _complete_vectors(connection, page_id, find_embedder, recompute=recompute)
        page = source.page()
        if not source.deleted and _has_newer(connection, source):
            # A full load from a dump brought a later revision than the last edit we saw.
            applied = _complete_vectors(connection, page_id, find_embedder, recompute=recompute)
            applied.changes_searchable = _mark_searchable(connection, page_id)
            return applied
        if source.deleted or skip_reason(page):
            applied = _remove(connection, source)
        else:
            applied = _update(
                connection, source, page, find_embedder, count_tokens, recompute=recompute
            )
        if applied:
            return applied


def _read_source(connection: psycopg.Connection, page_id: int) -> Source | None:
    with connection.cursor(row_factory=class_row(Source)) as cursor:
        return cursor.execute(
            """SELECT page_id, title, namespace, model, revision_id, revised_at, wikitext, deleted,
                      fetched_at
               FROM article_sources WHERE page_id = %s""",
            (page_id,),
        ).fetchone()


def _has_newer(connection: psycopg.Connection, source: Source) -> bool:
    row = connection.execute(
        "SELECT revision_id FROM article_versions WHERE place_id = %s", (place_id(source.page_id),)
    ).fetchone()
    return row is not None and row[0] > source.revision_id


def _lock_unchanged(connection: psycopg.Connection, source: Source) -> bool:
    """Keep the page's text from changing until the transaction ends, unless it already has.

    A change is stored together with its text, so every change that is visible after this is about
    a text we have.
    """
    row = connection.execute(
        "SELECT fetched_at FROM article_sources WHERE page_id = %s FOR UPDATE", (source.page_id,)
    ).fetchone()
    return row is not None and row[0] == source.fetched_at


def _remove(connection: psycopg.Connection, source: Source) -> Applied | None:
    """Take a page out of search: it is gone, or it is a redirect or a disambiguation now."""
    with connection.transaction():
        if not _lock_unchanged(connection, source):
            return None
        # Its passages, vectors, and climate go with the row.
        removed = connection.execute(
            "DELETE FROM places WHERE id = %s", (place_id(source.page_id),)
        ).rowcount
        return Applied(
            "removed" if removed else "not_a_place",
            changes_searchable=_mark_searchable(connection, source.page_id),
        )


def _update(
    connection: psycopg.Connection,
    source: Source,
    page: Page,
    find_embedder: FindEmbedder,
    count_tokens: TokenCounter,
    *,
    recompute: bool,
) -> Applied | None:
    place = read_place(page)
    location = locate_page(connection, place)
    article = build_article(page, location, count_tokens)
    texts = [
        _Text(p.id, embedding_text(article.breadcrumb, p.passage.section_path, p.passage.text))
        for p in article.passages
    ]
    vectors = _embed(connection, texts, find_embedder, recompute=recompute)

    with connection.transaction():
        if not _lock_unchanged(connection, source) or not _lock_versions(connection, vectors):
            return None
        before = connection.execute(
            "SELECT breadcrumb FROM places WHERE id = %s FOR UPDATE", (place.id,)
        ).fetchone()
        places_changed = save_places(connection, {place.title: place}, {place.title: location})
        saved = save_articles(connection, [article])
        written = _save_vectors(connection, vectors)
        children = 0
        if before and before[0] != article.breadcrumb:
            children = _refresh_children(connection, place.id)
        changed = places_changed or saved.added or saved.replaced or written
        return Applied(
            "updated" if changed else "unchanged",
            passages_written=saved.passages_written,
            passages_deleted=saved.passages_deleted,
            vectors_written=written,
            texts_embedded=vectors.embedded,
            children_refreshed=children,
            changes_searchable=_mark_searchable(connection, source.page_id),
        )


def _complete_vectors(
    connection: psycopg.Connection, page_id: int, find_embedder: FindEmbedder, *, recompute: bool
) -> Applied:
    texts = [
        _Text(row[0], embedding_text(*row[1:]))
        for row in connection.execute(
            "SELECT id, breadcrumb, section_path, text FROM passages WHERE place_id = %s",
            (place_id(page_id),),
        )
    ]
    if not texts:
        return Applied("not_a_place")
    while True:
        vectors = _embed(connection, texts, find_embedder, recompute=recompute)
        with connection.transaction():
            if _lock_versions(connection, vectors):
                written = _save_vectors(connection, vectors)
                break
    return Applied(
        "updated" if written else "unchanged",
        vectors_written=written,
        texts_embedded=vectors.embedded,
    )


def locate_page(connection: psycopg.Connection, place: Place) -> Location:
    """Find a page's parent, country, and breadcrumb with the loader's own rules."""
    parent = None
    if place.parent_title:
        parent = (
            connection.execute(
                "SELECT id FROM places WHERE title = %s AND id <> %s ORDER BY page_id LIMIT 1",
                (place.parent_title, place.id),
            ).fetchone()
            or connection.execute(
                # The name can be a redirect, and only the loader knows those. The parent it found
                # before is a better guess than none.
                "SELECT parent_id FROM places WHERE id = %s AND parent_id IS NOT NULL",
                (place.id,),
            ).fetchone()
        )

    family = {place.title: place}
    if parent:
        rows = connection.execute(
            """WITH RECURSIVE up AS (
                   SELECT id, page_id, title, kind, parent_id, 1 AS depth FROM places WHERE id = %s
                   UNION ALL
                   SELECT p.id, p.page_id, p.title, p.kind, p.parent_id, up.depth + 1
                   FROM places p JOIN up ON p.id = up.parent_id WHERE up.depth < 20
               )
               SELECT up.page_id, up.title, up.kind, parent.title
               FROM up LEFT JOIN places parent ON parent.id = up.parent_id ORDER BY up.depth""",
            parent,
        ).fetchall()
        for page_id, title, kind, parent_title in rows:
            family.setdefault(title, Place(page_id, title, kind, None, parent_title, 0))
        # Under the parent's own name, which a redirect hides.
        place = Place(
            place.page_id, place.title, place.kind, place.status_template, rows[0][1],
            place.revision_id,
        )  # fmt: skip
        family[place.title] = place
    return locate(family)[place.title]


def _embed(
    connection: psycopg.Connection,
    texts: Sequence[_Text],
    find_embedder: FindEmbedder,
    *,
    recompute: bool,
) -> _Vectors:
    """Run the model over the passages that a live index version has no vector for.

    A passage's id is made from its text, so one that is stored has the right vector.
    """
    result = _Vectors()
    ids = [text.id for text in texts]
    computed: dict[str, dict[UUID, np.ndarray]] = {}
    for version in list_versions(connection):
        if version.status not in LIVE:
            continue
        result.considered.add(version.id)
        stored = set()
        if not recompute:
            stored = {
                row[0]
                for row in connection.execute(
                    sql.SQL("SELECT passage_id FROM {} WHERE passage_id = ANY(%s)").format(
                        version.table
                    ),
                    (ids,),
                )
            }
        missing = [text for text in texts if text.id not in stored]
        if not missing:
            continue
        embedder = find_embedder(version.model)
        if embedder is None:
            if version.status == "active":
                raise ModelMissingError(version.model)
            # `embed build` fills what is missing here, and refuses to activate before that.
            continue
        # Two versions can share a model.
        done = computed.setdefault(version.model, {})
        todo = [text for text in missing if text.id not in done]
        done.update(zip((t.id for t in todo), embedder.embed([t.text for t in todo]), strict=True))
        result.embedded += len(todo)
        result.by_version[version.id] = (version, {t.id: done[t.id] for t in missing})
    return result


def _lock_versions(connection: psycopg.Connection, vectors: _Vectors) -> bool:
    """Keep the index versions from changing until the transaction ends, unless one joined already.

    The model runs for seconds, and in that time a version can be created or come back from
    retirement. It would never get this page's vectors. With the lock, whoever changes a version
    waits for the pages that are being written, and then counts what is missing with them in place.
    Search only reads the table and does not wait.
    """
    connection.execute("LOCK TABLE index_versions IN SHARE MODE")
    live = {version.id for version in list_versions(connection) if version.status in LIVE}
    return live <= vectors.considered


def _save_vectors(connection: psycopg.Connection, vectors: _Vectors) -> int:
    written = 0
    for version, rows in vectors.by_version.values():
        with connection.cursor() as cursor:
            cursor.executemany(
                # The join leaves out passages that another update deleted while the model ran. An
                # equal vector is not written again, because each write costs the index a new entry.
                sql.SQL(
                    """INSERT INTO {} AS v (passage_id, embedding)
                       SELECT p.id, %s::halfvec FROM passages p WHERE p.id = %s
                       ON CONFLICT (passage_id) DO UPDATE SET embedding = excluded.embedding
                       WHERE (v.embedding <=> excluded.embedding) > {}"""
                ).format(version.table, sql.Literal(SAME_VECTOR)),
                [(HalfVector(vector), passage) for passage, vector in rows.items()],
            )
            written += cursor.rowcount
    return written


def _refresh_children(connection: psycopg.Connection, parent: str) -> int:
    """Ask for the articles directly below a renamed place again. Each of them does the same."""
    below = connection.execute(
        """WITH RECURSIVE down AS (
               SELECT id, 1 AS depth FROM places WHERE parent_id = %(parent)s
               UNION ALL
               SELECT p.id, down.depth + 1 FROM places p JOIN down ON p.parent_id = down.id
               WHERE down.depth < 20
           )
           SELECT count(*) FROM (SELECT 1 FROM down LIMIT %(limit)s) few""",
        {"parent": parent, "limit": MAX_DESCENDANTS + 1},
    ).fetchone()
    if below is None or below[0] > MAX_DESCENDANTS:
        return 0
    children = connection.execute(
        "SELECT page_id, title FROM places WHERE parent_id = %s", (parent,)
    ).fetchall()
    request_refresh(connection, children)
    return len(children)


def _mark_searchable(connection: psycopg.Connection, page_id: int) -> int:
    return connection.execute(
        """UPDATE article_changes SET searchable_at = clock_timestamp()
           WHERE page_id = %s AND searchable_at IS NULL""",
        (page_id,),
    ).rowcount
