"""The US travel advisory for a place's country, from a copy that a scheduled job refreshes."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx2
import psycopg
from pydantic import BaseModel

from travelamulet_ai.daily_usage import Connect
from travelamulet_ai.tools.state_department import (
    LABELS,
    OTHER_AREAS,
    Matched,
    match,
    read_entries,
)

logger = logging.getLogger(__name__)

SOURCE = "US Department of State"
# The feed has over 200 countries. Far fewer means it is broken, not that the world became safe.
MIN_COUNTRIES = 150

# The department advises its citizens about travel abroad.
DOMESTIC = frozenset(
    {
        "American Samoa",
        "Guam",
        "Northern Mariana Islands",
        "Puerto Rico",
        "U.S. Virgin Islands",
        "United States",
    }
)
# A country whose advisories are written for its parts. The strictest one speaks for the whole.
PARTS = {"Palestinian territories": ("Gaza Strip", "West Bank")}

type AdvisoryFailure = Literal[
    "unknown_place",
    "no_country",  # A continent, a topic, or a region that spans countries.
    "domestic",  # The United States and its territories.
    "none_found",
    "not_loaded",  # The feed was never read.
    "storage_unavailable",
]

MESSAGES: dict[AdvisoryFailure, str] = {
    "unknown_place": "There is no place with this id.",
    "no_country": "This place is not in one country, so no advisory applies to it.",
    "domestic": "The State Department issues no advisories for the United States.",
    "none_found": (
        "No advisory was found under the name of this country or territory. "
        "That does not mean that it is safe."
    ),
    "not_loaded": "The advisory for this place is unknown right now.",
    "storage_unavailable": "The advisory for this place is unknown right now.",
}


class Advisory(BaseModel):
    country: str
    level: int
    label: str
    reason: str | None
    summary: str
    url: str
    issued_at: datetime
    checked_at: datetime
    age_hours: float  # Since the feed last confirmed it.
    stale: bool
    source: str = SOURCE


class AdvisoryResult(BaseModel):
    """Either an advisory, or the reason why there is none. Never a guess."""

    status: Literal["ok", "unavailable"]
    advisory: Advisory | None = None
    reason: AdvisoryFailure | None = None
    message: str | None = None


class AdvisoryTool:
    """Reads only the database: a visitor never waits for the State Department."""

    def __init__(
        self,
        connect: Connect,
        stale_hours: float,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._connect = connect
        self._stale_hours = stale_hours
        self._now = now

    async def get(self, place_id: str) -> AdvisoryResult:
        try:
            async with self._connect() as connection:
                found = await self._find(connection, place_id)
        except psycopg.Error as error:
            logger.warning("advisory storage failed", extra={"error_type": type(error).__name__})
            found = "storage_unavailable"
        if isinstance(found, Advisory):
            return AdvisoryResult(status="ok", advisory=found)
        return AdvisoryResult(status="unavailable", reason=found, message=MESSAGES[found])

    async def _find(
        self, connection: psycopg.AsyncConnection, place_id: str
    ) -> Advisory | AdvisoryFailure:
        place = await (
            await connection.execute(
                "SELECT country, breadcrumb FROM places WHERE id = %s", (place_id,)
            )
        ).fetchone()
        if place is None:
            return "unknown_place"
        country, breadcrumb = place
        # Bethlehem's country is the Palestinian territories, and its advisory the West Bank's.
        within = [area for area in OTHER_AREAS if area in breadcrumb.split(" > ")]
        areas = within or list(PARTS.get(country, (country,) if country else ()))
        if not areas:
            return "no_country"
        if country in DOMESTIC:
            return "domestic"
        row = await (
            await connection.execute(
                """SELECT country, level, reason, summary, url, issued_at, checked_at
                   FROM travel_advisories WHERE country = ANY(%s)
                   ORDER BY level DESC, country LIMIT 1""",
                (areas,),
            )
        ).fetchone()
        if row is None:
            loaded = await (
                await connection.execute("SELECT EXISTS (SELECT 1 FROM travel_advisories)")
            ).fetchone()
            return "none_found" if loaded and loaded[0] else "not_loaded"
        name, level, reason, summary, url, issued_at, checked_at = row
        age_hours = (self._now() - checked_at).total_seconds() / 3600
        return Advisory(
            country=name,
            level=level,
            label=LABELS[level],
            reason=reason,
            summary=summary,
            url=url,
            # The feed writes midnight UTC as the evening before in Washington. In UTC the date
            # is the one on the department's page.
            issued_at=issued_at.astimezone(UTC),
            checked_at=checked_at.astimezone(UTC),
            age_hours=round(max(age_hours, 0), 1),
            stale=age_hours > self._stale_hours,
        )


class RefreshError(Exception):
    """The feed was not usable. The stored advisories are unchanged."""


class NoPlacesError(RefreshError):
    """Wikivoyage is not loaded yet."""


@dataclass(frozen=True, slots=True)
class Refresh:
    matched: Matched
    countries_without: list[str]
    written: int


async def refresh(connect: Connect, http: httpx2.AsyncClient, url: str, *, apply: bool) -> Refresh:
    """Read the feed and store it in one transaction. A country the feed no longer has keeps its
    row, whose `checked_at` then shows its age."""
    try:
        response = await http.get(url)
        response.raise_for_status()
        entries, unreadable = read_entries(response.json())
    except (httpx2.HTTPError, ValueError) as error:
        raise RefreshError(f"could not read the feed: {type(error).__name__}: {error}") from error

    async with connect() as connection:
        rows = await connection.execute(
            "SELECT DISTINCT country FROM places WHERE country IS NOT NULL"
        )
        countries = [row[0] for row in await rows.fetchall()]
        if not countries:
            raise NoPlacesError("there are no places to match the feed with: load Wikivoyage first")
        matched = match(entries, countries)
        matched.unreadable = unreadable
        if len(matched.by_country) < MIN_COUNTRIES:
            raise RefreshError(
                f"only {len(matched.by_country)} countries matched, expected {MIN_COUNTRIES}"
            )
        if apply:
            await _store(connection, matched, datetime.now(UTC))
    without = sorted(set(countries) - set(matched.by_country) - DOMESTIC)
    return Refresh(matched, without, len(matched.by_country) if apply else 0)


async def _store(connection: psycopg.AsyncConnection, matched: Matched, now: datetime) -> None:
    async with connection.transaction(), connection.cursor() as cursor:
        await cursor.executemany(
            """INSERT INTO travel_advisories
                   (country, feed_title, level, reason, summary, url, issued_at, checked_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (country) DO UPDATE SET
                   feed_title = excluded.feed_title, level = excluded.level,
                   reason = excluded.reason, summary = excluded.summary, url = excluded.url,
                   issued_at = excluded.issued_at, checked_at = excluded.checked_at""",
            [
                (country, e.name, e.level, e.reason, e.summary, e.url, e.issued_at, now)
                for country, e in sorted(matched.by_country.items())
            ],
        )
