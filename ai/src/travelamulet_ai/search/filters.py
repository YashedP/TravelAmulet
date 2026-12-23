"""Hard limits: which places a search may return at all."""

from collections.abc import Sequence
from dataclasses import dataclass, field

import psycopg

# Kinds that are somewhere to go. Travel topics, continents, and phrasebooks are not.
DEFAULT_KINDS = ("country", "region", "city", "district", "park", "itinerary")
KINDS = (*DEFAULT_KINDS, "continent", "topic", "other")

# Up to this many places, reading every passage in them is exact and fast. An index over the whole
# world would walk past thousands of passages elsewhere to find the few inside.
SCAN_PLACES = 600

# Names people use that Wikivoyage has no working hierarchy for.
_GROUPS = {
    "Latin America": (
        "Mexico",
        "Central America",
        "South America",
        "Cuba",
        "Dominican Republic",
        "Puerto Rico",
    )
}


@dataclass(frozen=True, slots=True)
class Filters:
    """`region_in` and `region_not_in` are article titles: a continent, a country, a region, or a
    city. A place is in a region when the region is the place or anywhere above it."""

    region_in: Sequence[str] = field(default=())
    region_not_in: Sequence[str] = field(default=())
    kinds: Sequence[str] = DEFAULT_KINDS


class UnknownRegionError(Exception):
    """A limit names a region that has no article. Dropping it silently would break the limit."""

    def __init__(self, names: Sequence[str]) -> None:
        super().__init__(f"unknown regions: {', '.join(names)}")
        self.names = list(names)


# Dive guides are "other" by their template, but they are about one place.
ALLOWED_KIND = """(l.kind = ANY(%(kinds)s)
    OR (l.status_template LIKE '%%diveguide' AND %(dive_guides)s))"""


def kind_parameters(filters: Filters) -> dict[str, object]:
    return {
        "kinds": list(filters.kinds),
        "dive_guides": tuple(filters.kinds) == DEFAULT_KINDS,
    }


async def allowed_places(connection: psycopg.AsyncConnection, filters: Filters) -> list[str] | None:
    """The ids of the places inside the regions asked for, or None when there is no such limit."""
    if not filters.region_in and not filters.region_not_in:
        return None
    wanted = _expand(filters.region_in)
    unwanted = _expand(filters.region_not_in)
    cursor = await connection.execute(
        "SELECT title FROM places WHERE title = ANY(%s)", ([*wanted, *unwanted],)
    )
    known = {row[0] for row in await cursor.fetchall()}
    if unknown := [name for name in dict.fromkeys([*wanted, *unwanted]) if name not in known]:
        raise UnknownRegionError(unknown)
    cursor = await connection.execute(
        """WITH RECURSIVE inside AS (
               SELECT id FROM places WHERE title = ANY(%(wanted)s)
               UNION
               SELECT p.id FROM places p JOIN inside ON p.parent_id = inside.id
           ), outside AS (
               SELECT id FROM places WHERE title = ANY(%(unwanted)s)
               UNION
               SELECT p.id FROM places p JOIN outside ON p.parent_id = outside.id
           )
           SELECT id FROM places
           WHERE (%(anywhere)s OR id IN (SELECT id FROM inside))
             AND id NOT IN (SELECT id FROM outside)""",
        {"wanted": wanted, "unwanted": unwanted, "anywhere": not wanted},
    )
    return [row[0] for row in await cursor.fetchall()]


def _expand(names: Sequence[str]) -> list[str]:
    return [title for name in names for title in _GROUPS.get(name, (name,))]
