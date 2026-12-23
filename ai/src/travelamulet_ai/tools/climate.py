"""The climate of a place: read once from Open-Meteo, then kept in PostgreSQL."""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx2
import psycopg
from pydantic import BaseModel

from travelamulet_ai.daily_usage import Connect, DailyUsage
from travelamulet_ai.tools.open_meteo import (
    CALLS_PER_PLACE,
    FIRST_YEAR,
    LAST_YEAR,
    USER_AGENT,
    WET_DAY_MM,
    MonthMeans,
    SourceError,
    fetch_year,
)

logger = logging.getLogger(__name__)

METER = "open_meteo_calls"
# After a failure, leave Open-Meteo alone for this long instead of making every visitor wait.
PAUSE_SECONDS = {"source_unavailable": 30, "source_limit": 600}

# An article about one of these is about too much or too little to have a climate.
NO_CLIMATE_KINDS = ("continent", "topic", "itinerary")
LARGE_KINDS = ("country", "region")
# Where the longest guide is not the obvious choice.
SPOT_OVERRIDES = {"United States": "New York City"}

# The town below a place that the guide says the most about, its districts included.
_MOST_DESCRIBED_TOWN = """
    WITH RECURSIVE below AS (
        SELECT %(id)s::text AS id, NULL::text AS town
        UNION ALL
        SELECT p.id, coalesce(b.town, CASE WHEN p.kind = 'city' AND p.latitude IS NOT NULL
                                           AND p.longitude IS NOT NULL THEN p.id END)
        FROM places p JOIN below b ON p.parent_id = b.id
    ) CYCLE id SET is_cycle USING path
    SELECT t.id, t.title, t.latitude, t.longitude
    FROM below b JOIN places t ON t.id = b.town LEFT JOIN passages q ON q.place_id = b.id
    GROUP BY t.id
    ORDER BY (t.title = %(override)s) DESC NULLS LAST, sum(q.token_count) DESC NULLS LAST, t.id
    LIMIT 1
"""

type ClimateFailure = Literal[
    "unknown_place",
    "no_location",  # The place has no coordinates, or is not one spot on the map.
    "source_unavailable",
    "source_limit",
    "storage_unavailable",
]

MESSAGES: dict[ClimateFailure, str] = {
    "unknown_place": "There is no place with this id.",
    "no_location": "The climate of this place is unknown: it is not one spot on the map.",
    "source_unavailable": "The climate of this place is unknown right now. The source failed.",
    "source_limit": "The climate of this place is unknown today. The source's limit is reached.",
    "storage_unavailable": "The climate of this place is unknown right now. Storage failed.",
}


class ClimateMonth(BaseModel):
    month: int
    high_c: float
    low_c: float
    high_f: int
    low_f: int
    wet_days: int


class Climate(BaseModel):
    place_id: str
    place: str
    # The spot the numbers were read at. Null when the place itself is that spot.
    at: str | None
    spot_place_id: str
    months: list[ClimateMonth]  # January first.
    first_year: int
    last_year: int
    wet_day_mm: float = WET_DAY_MM
    source: str = "Open-Meteo.com"
    source_url: str = "https://open-meteo.com/"
    fetched_at: datetime


class ClimateResult(BaseModel):
    """Either a climate, or the reason why it is unknown. Never a guess."""

    status: Literal["ok", "unavailable"]
    climate: Climate | None = None
    reason: ClimateFailure | None = None
    message: str | None = None


@dataclass(frozen=True, slots=True)
class Spot:
    place_id: str
    title: str
    latitude: float
    longitude: float


@dataclass(frozen=True, slots=True)
class _Place:
    id: str
    title: str
    kind: str


class _Unknown(Exception):  # noqa: N818 - an answer, not a bug.
    def __init__(self, reason: ClimateFailure) -> None:
        super().__init__(reason)
        self.reason: ClimateFailure = reason


class ClimateTool:
    def __init__(
        self,
        connect: Connect,
        http: httpx2.AsyncClient,
        url: str,
        daily_calls: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._connect = connect
        self._http = http
        self._url = url
        self._usage = DailyUsage(connect)
        self._daily_calls = daily_calls
        self._clock = clock
        self._paused_until = 0.0
        self._pause_reason: Literal["source_unavailable", "source_limit"] = "source_unavailable"
        self._reading: dict[str, asyncio.Task[None]] = {}

    async def get(self, place_id: str) -> ClimateResult:
        try:
            return ClimateResult(status="ok", climate=await self._get(place_id))
        except _Unknown as unknown:
            reason = unknown.reason
        except SourceError as error:
            logger.warning("climate source failed", extra={"detail": str(error)})
            reason = error.reason
        except psycopg.Error as error:
            logger.warning("climate storage failed", extra={"error_type": type(error).__name__})
            reason = "storage_unavailable"
        return ClimateResult(status="unavailable", reason=reason, message=MESSAGES[reason])

    async def _get(self, place_id: str) -> Climate:
        async with self._connect() as connection:
            if stored := await _load(connection, place_id):
                return stored
            place, spot = await find_spot(connection, place_id)
        # No connection is held while Open-Meteo works on it.
        await self._read_once(spot)
        async with self._connect() as connection:
            if place.id != spot.place_id:
                await _copy(connection, place.id, spot.place_id)
            if stored := await _load(connection, place_id):
                return stored
        raise SourceError("source_unavailable", "the place changed while its climate was read")

    async def _read_once(self, spot: Spot) -> None:
        """Read a spot's climate unless it is stored. Callers who want the same spot share one
        request, and it goes on when a visitor leaves: the next one finds the result."""
        task = self._reading.get(spot.place_id)
        if task is None:
            task = asyncio.create_task(self._read(spot))
            self._reading[spot.place_id] = task

            def forget(done: asyncio.Task) -> None:
                self._reading.pop(spot.place_id, None)
                if not done.cancelled():
                    done.exception()  # Seen, also when nobody waits any more.

            task.add_done_callback(forget)
        await asyncio.shield(task)

    async def _read(self, spot: Spot) -> None:
        async with self._connect() as connection:
            if await _load(connection, spot.place_id):
                return
        if self._clock() < self._paused_until:
            raise SourceError(self._pause_reason, "waiting after an earlier failure")
        day = datetime.now(UTC).date()
        if await self._usage.take(day, {METER: (CALLS_PER_PLACE, self._daily_calls)}):
            raise SourceError("source_limit", "our own daily limit is reached")
        try:
            months = await fetch_year(self._http, self._url, spot.latitude, spot.longitude)
        except SourceError as error:
            self._paused_until = self._clock() + PAUSE_SECONDS[error.reason]
            self._pause_reason = error.reason
            raise
        async with self._connect() as connection:
            await _store(connection, spot, months)

    async def close(self) -> None:
        for task in list(self._reading.values()):
            task.cancel()
        await self._http.aclose()


def build_http(timeout_seconds: float) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=timeout_seconds, headers={"User-Agent": USER_AGENT})


async def find_spot(connection: psycopg.AsyncConnection, place_id: str) -> tuple[_Place, Spot]:
    """Choose where to read a place's climate.

    A town, park, or district is its own spot. A country or region is read at the town that the
    guide says the most about: the middle of a large country is usually a place where nobody goes.
    Without such a town, its own coordinates are used.
    """
    row = await (
        await connection.execute(
            "SELECT id, title, kind, latitude, longitude FROM places WHERE id = %s", (place_id,)
        )
    ).fetchone()
    if row is None:
        raise _Unknown("unknown_place")
    place = _Place(*row[:3])
    if place.kind in NO_CLIMATE_KINDS:
        raise _Unknown("no_location")
    if place.kind in LARGE_KINDS:
        town = await (
            await connection.execute(
                _MOST_DESCRIBED_TOWN,
                {"id": place.id, "override": SPOT_OVERRIDES.get(place.title)},
            )
        ).fetchone()
        if town:
            return place, Spot(*town)
    if row[3] is None or row[4] is None:
        raise _Unknown("no_location")
    return place, Spot(place.id, place.title, row[3], row[4])


async def _load(connection: psycopg.AsyncConnection, place_id: str) -> Climate | None:
    # An editor may correct a spot's coordinates. A tenth of a degree is about 10 km, the size of
    # Open-Meteo's grid cells, so a smaller move changes nothing.
    row = await (
        await connection.execute(
            """SELECT p.title, p.kind, s.id, s.title, c.months, c.first_year, c.last_year,
                      c.fetched_at
               FROM place_climates c
               JOIN places p ON p.id = c.place_id JOIN places s ON s.id = c.spot_place_id
               WHERE c.place_id = %s AND abs(s.latitude - c.latitude) < 0.1
                 AND abs(s.longitude - c.longitude) < 0.1""",
            (place_id,),
        )
    ).fetchone()
    if row is None:
        return None
    title, kind, spot_id, spot_title, months, first_year, last_year, fetched_at = row
    return Climate(
        place_id=place_id,
        place=title,
        at=spot_title if kind in LARGE_KINDS else None,
        spot_place_id=spot_id,
        months=[
            ClimateMonth(
                month=number,
                **month,
                high_f=fahrenheit(month["high_c"]),
                low_f=fahrenheit(month["low_c"]),
            )
            for number, month in enumerate(months, start=1)
        ],
        first_year=first_year,
        last_year=last_year,
        fetched_at=fetched_at,
    )


async def _store(connection: psycopg.AsyncConnection, spot: Spot, months: list[MonthMeans]) -> None:
    await connection.execute(
        """INSERT INTO place_climates
               (place_id, spot_place_id, latitude, longitude, first_year, last_year, months,
                fetched_at)
           VALUES (%(id)s, %(id)s, %(latitude)s, %(longitude)s, %(first)s, %(last)s, %(months)s,
                   %(now)s)
           ON CONFLICT (place_id) DO UPDATE SET
               spot_place_id = excluded.spot_place_id, latitude = excluded.latitude,
               longitude = excluded.longitude, first_year = excluded.first_year,
               last_year = excluded.last_year, months = excluded.months,
               fetched_at = excluded.fetched_at""",
        {
            "id": spot.place_id,
            "latitude": spot.latitude,
            "longitude": spot.longitude,
            "first": FIRST_YEAR,
            "last": LAST_YEAR,
            "months": json.dumps([month.model_dump() for month in months]),
            "now": datetime.now(UTC),
        },
    )


async def _copy(connection: psycopg.AsyncConnection, place_id: str, spot_id: str) -> None:
    """Give a country or region the climate of its spot."""
    await connection.execute(
        """INSERT INTO place_climates
               (place_id, spot_place_id, latitude, longitude, first_year, last_year, months,
                fetched_at)
           SELECT %s, spot_place_id, latitude, longitude, first_year, last_year, months, fetched_at
           FROM place_climates WHERE place_id = %s
           ON CONFLICT (place_id) DO UPDATE SET
               spot_place_id = excluded.spot_place_id, latitude = excluded.latitude,
               longitude = excluded.longitude, first_year = excluded.first_year,
               last_year = excluded.last_year, months = excluded.months,
               fetched_at = excluded.fetched_at""",
        (place_id, spot_id),
    )


def fahrenheit(celsius: float) -> int:
    return round(celsius * 9 / 5 + 32)
