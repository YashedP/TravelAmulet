"""Index versions: one set of vectors per embedding model, one of them active.

Each version keeps its vectors in a table of its own, passage_vectors_<id>. A new model is built
beside the old one, and activating it changes one row, so no search ever sees half an index.

    building -> ready -> active -> retired -> (build again) -> ready
                  ^        |
                  +--------+  when it is kept for the way back

Live updates write to every version that is not retired.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import numpy as np
import psycopg
from pgvector import HalfVector
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg.rows import class_row

from travelamulet_ai.embedding import Embedder, Model
from travelamulet_ai.wikivoyage.split import embedding_text

DISTANCE = "cosine"
# pgvector's defaults are m = 16 and ef_construction = 64. docs/search-data.md has the measurements
# behind these.
HNSW_M = 16
HNSW_EF_CONSTRUCTION = 128
PASSAGES_PER_TRANSACTION = 1024

_COLUMNS = "id, model, dimensions, distance, status, created_at"


class IndexVersionError(Exception):
    """An operator asked for something the index versions do not allow."""


@dataclass(frozen=True, slots=True)
class IndexVersion:
    id: int
    model: str
    dimensions: int
    distance: str
    status: str
    created_at: datetime

    @property
    def table(self) -> sql.Identifier:
        return sql.Identifier(f"passage_vectors_{self.id}")


def list_versions(connection: psycopg.Connection) -> list[IndexVersion]:
    with connection.cursor(row_factory=class_row(IndexVersion)) as cursor:
        return cursor.execute(f"SELECT {_COLUMNS} FROM index_versions ORDER BY id").fetchall()  # noqa: S608


def active_version(connection: psycopg.Connection) -> IndexVersion | None:
    """The version search reads."""
    return next((v for v in list_versions(connection) if v.status == "active"), None)


def get_version(connection: psycopg.Connection, version_id: int) -> IndexVersion:
    for version in list_versions(connection):
        if version.id == version_id:
            return version
    raise IndexVersionError(f"there is no index version {version_id}")


def create_version(connection: psycopg.Connection, model: Model) -> IndexVersion:
    with connection.transaction(), connection.cursor(row_factory=class_row(IndexVersion)) as cursor:
        version = cursor.execute(
            f"""INSERT INTO index_versions (model, dimensions, distance, status, created_at)
                VALUES (%s, %s, %s, 'building', %s) RETURNING {_COLUMNS}""",  # noqa: S608
            (model.name, model.dimensions, DISTANCE, datetime.now(UTC)),
        ).fetchone()
        if version is None:
            raise RuntimeError("INSERT returned no row")
        # Halfvec stores 2 bytes per number instead of 4, which halves the index in memory.
        cursor.execute(
            sql.SQL(
                """CREATE TABLE {} (
                    passage_id UUID PRIMARY KEY REFERENCES passages(id) ON DELETE CASCADE,
                    embedding halfvec({}) NOT NULL
                )"""
            ).format(version.table, sql.Literal(version.dimensions))
        )
    return version


def count_missing(connection: psycopg.Connection, version: IndexVersion) -> int:
    row = connection.execute(
        sql.SQL(
            """SELECT count(*) FROM passages p
               WHERE NOT EXISTS (SELECT 1 FROM {} v WHERE v.passage_id = p.id)"""
        ).format(version.table)
    ).fetchone()
    return row[0] if row else 0


def embed_missing(
    connection: psycopg.Connection,
    version: IndexVersion,
    embedder: Embedder,
    limit: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Embed the passages this version has no vector for, and return how many that was.

    Every batch is its own transaction, so stopping loses at most one of them.
    """
    if embedder.model.name != version.model:
        raise IndexVersionError(f"version {version.id} holds vectors of {version.model}")
    register_vector(connection)
    # Longest first: passages of one length waste no padding, and memory peaks at the start.
    missing = [
        row[0]
        for row in connection.execute(
            sql.SQL(
                """SELECT p.id FROM passages p
                   WHERE NOT EXISTS (SELECT 1 FROM {} v WHERE v.passage_id = p.id)
                   ORDER BY p.token_count DESC, p.id LIMIT %s"""
            ).format(version.table),
            (limit,),
        )
    ]
    done = 0
    for start in range(0, len(missing), PASSAGES_PER_TRANSACTION):
        rows = connection.execute(
            """SELECT id, breadcrumb, section_path, text FROM passages
               WHERE id = ANY(%s) ORDER BY token_count DESC, id""",
            (missing[start : start + PASSAGES_PER_TRANSACTION],),
        ).fetchall()
        vectors = list(embedder.embed([embedding_text(*row[1:]) for row in rows]))
        done += _save_vectors(connection, version, [row[0] for row in rows], vectors)
        if progress:
            progress(min(start + PASSAGES_PER_TRANSACTION, len(missing)), len(missing))
    return done


def _save_vectors(
    connection: psycopg.Connection,
    version: IndexVersion,
    ids: Sequence[UUID],
    vectors: Sequence[np.ndarray],
) -> int:
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "CREATE TEMP TABLE new_vectors (passage_id UUID, embedding halfvec({})) "
                "ON COMMIT DROP"
            ).format(sql.Literal(version.dimensions))
        )
        with cursor.copy("COPY new_vectors FROM STDIN WITH (FORMAT BINARY)") as copy:
            copy.set_types(["uuid", "halfvec"])
            for passage_id, vector in zip(ids, vectors, strict=True):
                copy.write_row((passage_id, HalfVector(vector)))
        # The join leaves out passages that an update deleted while the model ran.
        return cursor.execute(
            sql.SQL(
                """INSERT INTO {} (passage_id, embedding)
                   SELECT n.passage_id, n.embedding FROM new_vectors n
                   JOIN passages p ON p.id = n.passage_id
                   ON CONFLICT (passage_id) DO NOTHING"""
            ).format(version.table)
        ).rowcount


def finish_build(
    connection: psycopg.Connection, version: IndexVersion, index_memory: str = "256MB"
) -> None:
    """Build the HNSW index if it is not there yet, and mark a complete version ready."""
    if missing := count_missing(connection, version):
        raise IndexVersionError(f"version {version.id} still lacks {missing:,} vectors")
    if not _index_is_valid(connection, version):
        _build_index(connection, version, index_memory)
    connection.execute(sql.SQL("ANALYZE {}").format(version.table))
    connection.execute(
        """UPDATE index_versions SET status = 'ready'
           WHERE id = %s AND status IN ('building', 'retired')""",
        (version.id,),
    )


def _index_name(version: IndexVersion) -> str:
    return f"passage_vectors_{version.id}_hnsw"


def _index_is_valid(connection: psycopg.Connection, version: IndexVersion) -> bool:
    row = connection.execute(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s)",
        (_index_name(version),),
    ).fetchone()
    return row is not None and row[0]


def _build_index(connection: psycopg.Connection, version: IndexVersion, index_memory: str) -> None:
    """Build it while live updates go on writing to the table.

    A plain CREATE INDEX would make every edit wait until it is done, also in the version that
    search reads, because a page is written to all versions in one transaction.
    """
    index = sql.Identifier(_index_name(version))
    # A concurrent build that breaks off leaves an index that nobody may use.
    connection.execute(sql.SQL("DROP INDEX CONCURRENTLY IF EXISTS {}").format(index))
    connection.execute("SELECT set_config('maintenance_work_mem', %s, false)", (index_memory,))
    # Parallel workers would need that much shared memory, and containers get 64 MB.
    connection.execute("SET max_parallel_maintenance_workers = 0")
    try:
        connection.execute(
            sql.SQL(
                """CREATE INDEX CONCURRENTLY {} ON {} USING hnsw (embedding halfvec_cosine_ops)
                   WITH (m = {}, ef_construction = {})"""
            ).format(index, version.table, sql.Literal(HNSW_M), sql.Literal(HNSW_EF_CONSTRUCTION))
        )
    finally:
        if not connection.broken:
            connection.execute("RESET maintenance_work_mem")
            connection.execute("RESET max_parallel_maintenance_workers")


def activate(connection: psycopg.Connection, version_id: int, *, keep_old: bool = False) -> None:
    """Point search at a ready version, in one transaction.

    The version it replaces is retired. With keep_old it stays ready: live updates go on filling
    it, so that switching back needs no build.
    """
    with connection.transaction():
        connection.execute("LOCK TABLE index_versions IN SHARE ROW EXCLUSIVE MODE")
        version = get_version(connection, version_id)
        if version.status == "active":
            return
        if version.status != "ready":
            raise IndexVersionError(f"version {version_id} is {version.status}: build it first")
        if missing := count_missing(connection, version):
            raise IndexVersionError(
                f"version {version_id} lacks {missing:,} vectors: build it again first"
            )
        connection.execute(
            "UPDATE index_versions SET status = %s WHERE status = 'active'",
            ("ready" if keep_old else "retired",),
        )
        connection.execute(
            "UPDATE index_versions SET status = 'active' WHERE id = %s", (version_id,)
        )


def retire(connection: psycopg.Connection, version_id: int) -> None:
    """Stop filling a version. `build` completes it when it is needed again."""
    with connection.transaction():
        connection.execute("LOCK TABLE index_versions IN SHARE ROW EXCLUSIVE MODE")
        if get_version(connection, version_id).status == "active":
            raise IndexVersionError(f"version {version_id} is active: activate another one first")
        connection.execute(
            "UPDATE index_versions SET status = 'retired' WHERE id = %s", (version_id,)
        )


def drop_version(connection: psycopg.Connection, version_id: int) -> None:
    with connection.transaction():
        connection.execute("LOCK TABLE index_versions IN SHARE ROW EXCLUSIVE MODE")
        version = get_version(connection, version_id)
        if version.status == "active":
            raise IndexVersionError(f"version {version_id} is active: activate another one first")
        connection.execute(sql.SQL("DROP TABLE {}").format(version.table))
        connection.execute("DELETE FROM index_versions WHERE id = %s", (version_id,))
