"""Word search: PostgreSQL full text search, with the weight of rare words added.

A question ANDed together finds nothing, because no passage holds every word of it. ORed, it finds
half the corpus, and ts_rank_cd cannot tell a rare word from a common one. So each word counts by
its inverse document frequency, as in BM25, and only passages with one of the rarer words are
ranked. PostgreSQL already keeps the frequencies: ANALYZE stores them for the commonest words.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import psycopg

from travelamulet_ai.search.filters import (
    ALLOWED_KIND,
    SCAN_PLACES,
    Filters,
    kind_parameters,
)

# Rank at most about this share of the passages: 8,000 of 400,000. More changed the results little,
# and the time grows with it.
CANDIDATE_SHARE = 0.02
# Every part of a passage counts the same. The stored weights favour titles, which lets "Safari
# West" win every question about a safari.
_WEIGHTS = "{1, 1, 1, 1}"
# Divide by 1 + log(length), so a long passage does not win by its length.
_NORMALIZATION = 1


@dataclass(frozen=True, slots=True)
class Statistics:
    """What ANALYZE knows. Old numbers only make the ranking a little worse."""

    # The share of passages that hold a word, for the words common enough to be listed.
    frequencies: Mapping[str, float]

    def share(self, word: str) -> float:
        # A word that is not listed is rarer than every word that is.
        return self.frequencies.get(word, min(self.frequencies.values(), default=0.01) / 2)


async def read_statistics(connection: psycopg.AsyncConnection) -> Statistics:
    cursor = await connection.execute(
        """SELECT most_common_elems::text::text[], most_common_elem_freqs FROM pg_stats
           WHERE schemaname = ANY(current_schemas(false))
             AND tablename = 'passages' AND attname = 'search_text'"""
    )
    row = await cursor.fetchone()
    # The shares end in three extra numbers, which zip leaves out.
    return Statistics(dict(zip(row[0], row[1], strict=False)) if row and row[0] else {})


async def search_words(
    connection: psycopg.AsyncConnection,
    question: str,
    statistics: Statistics,
    filters: Filters,
    places: Sequence[str] | None,
    limit: int,
) -> list[tuple[str, str, float]]:
    """Return (passage id, place id, score), best first."""
    cursor = await connection.execute(
        "SELECT tsvector_to_array(to_tsvector('english', %s))", (question,)
    )
    row = await cursor.fetchone()
    words = row[0] if row else []
    if not words:
        return []
    share = {word: statistics.share(word) for word in words}
    small = places is not None and len(places) <= SCAN_PLACES

    parameters: dict[str, object] = {
        "candidates": " | ".join(_quote(word) for word in (words if small else _rarest(share))),
        "places": list(places or []),
        "limit": limit,
        **kind_parameters(filters),
    }
    parts = []
    for number, word in enumerate(words):
        parameters[f"word_{number}"] = _quote(word)
        parameters[f"weight_{number}"] = math.log(1 / share[word])
        parts.append(
            f"%(weight_{number})s::float8 * "
            f"ts_rank('{_WEIGHTS}', words, %(word_{number})s::tsquery, {_NORMALIZATION})"
        )
    # Every passage of a small region is read by its place, so common words can count there too.
    # In a large one the words come first, and the region only drops rows.
    if small:
        source = "unnest(%(places)s::text[]) AS inside(id) JOIN passages ON place_id = inside.id"
        inside = "TRUE"
    else:
        source = "passages"
        inside = "TRUE" if places is None else "place_id IN (SELECT unnest(%(places)s::text[]))"
    # A long search_text is stored compressed, and every ts_rank would unpack it again. Adding
    # nothing to it unpacks it once, and OFFSET 0 keeps the planner from undoing that.
    cursor = await connection.execute(
        f"""SELECT p.id::text, p.place_id, p.score
            FROM (
                SELECT id, place_id, {" + ".join(parts)} AS score FROM (
                    SELECT passages.id, place_id, search_text || ''::tsvector AS words FROM {source}
                    WHERE search_text @@ %(candidates)s::tsquery AND {inside}
                    OFFSET 0
                ) unpacked
            ) p JOIN places l ON l.id = p.place_id
            WHERE {ALLOWED_KIND}
            ORDER BY p.score DESC, p.id LIMIT %(limit)s""",  # noqa: S608 - only constants
        parameters,
    )
    return await cursor.fetchall()


def _rarest(share: Mapping[str, float]) -> list[str]:
    chosen: list[str] = []
    total = 0.0
    for word in sorted(share, key=lambda word: (share[word], word)):
        total += share[word]
        if chosen and total > CANDIDATE_SHARE:
            break
        chosen.append(word)
    return chosen


def _quote(word: str) -> str:
    """Write a lexeme so that to-tsquery parsing sees one word and no operators."""
    return "'" + word.replace("\\", "\\\\").replace("'", "''") + "'"
