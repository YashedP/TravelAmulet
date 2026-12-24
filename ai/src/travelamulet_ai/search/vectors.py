"""Vector search in one index version, usually the active one."""

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import psycopg
from pgvector import HalfVector
from psycopg import sql

from travelamulet_ai.search.filters import (
    ALLOWED_KIND,
    SCAN_PLACES,
    Filters,
    kind_parameters,
)

# docs/search-data.md has the measurement: 98.4% of the true top 10.
EF_SEARCH = 200


@dataclass(frozen=True, slots=True)
class Index:
    id: int
    model: str
    dimensions: int
    active: bool = True


async def active_index(connection: psycopg.AsyncConnection) -> Index | None:
    """Read for every search, so activating another version needs no restart."""
    return next((index for index in await complete_indexes(connection) if index.active), None)


async def complete_indexes(connection: psycopg.AsyncConnection) -> list[Index]:
    """The versions that could answer a search: the active one, and those that are ready."""
    cursor = await connection.execute(
        """SELECT id, model, dimensions, status = 'active' FROM index_versions
           WHERE status IN ('ready', 'active') ORDER BY id"""
    )
    return [Index(*row) for row in await cursor.fetchall()]


async def search_vectors(
    connection: psycopg.AsyncConnection,
    index: Index,
    vector: np.ndarray,
    filters: Filters,
    places: Sequence[str] | None,
    limit: int,
) -> list[tuple[str, str, float]]:
    """Return (passage id, place id, cosine similarity), best first."""
    table = sql.Identifier(f"passage_vectors_{index.id}")
    parameters = {
        "vector": HalfVector(vector).to_text(),
        "places": None if places is None else list(places),
        "limit": limit,
        **kind_parameters(filters),
    }
    if places is not None and len(places) <= SCAN_PLACES:
        query = sql.SQL(
            """WITH inside AS MATERIALIZED (
                   SELECT p.id, p.place_id, v.embedding
                   FROM places l JOIN passages p ON p.place_id = l.id
                   JOIN {table} v ON v.passage_id = p.id
                   WHERE l.id = ANY(%(places)s::text[]) AND {allowed}
               )
               SELECT id::text, place_id, 1 - (embedding <=> %(vector)s::halfvec) FROM inside
               ORDER BY embedding <=> %(vector)s::halfvec, id LIMIT %(limit)s"""
        )
    else:
        query = sql.SQL(
            """SELECT p.id::text, p.place_id, 1 - (v.embedding <=> %(vector)s::halfvec)
               FROM {table} v JOIN passages p ON p.id = v.passage_id
               JOIN places l ON l.id = p.place_id
               WHERE (%(places)s::text[] IS NULL OR p.place_id = ANY(%(places)s::text[]))
                 AND {allowed}
               ORDER BY v.embedding <=> %(vector)s::halfvec LIMIT %(limit)s"""
        )
    async with connection.transaction():
        # strict_order goes on walking the index when the limits leave too few results.
        await connection.execute(
            """SELECT set_config('hnsw.ef_search', %s, true),
                      set_config('hnsw.iterative_scan', 'strict_order', true)""",
            (str(max(EF_SEARCH, limit)),),
        )
        cursor = await connection.execute(
            query.format(table=table, allowed=sql.SQL(ALLOWED_KIND)), parameters
        )
        return await cursor.fetchall()
