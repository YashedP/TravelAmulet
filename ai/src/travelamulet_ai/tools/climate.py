"""The climate of a place: read once from Open-Meteo, then kept in PostgreSQL.

A visitor only ever gets what is stored. A place without a climate is written down in
`climate_requests`, and `fill_forever` reads those in the background.
"""

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx2
import psycopg
from pydantic import BaseModel

from travelamulet_ai.daily_usage import Connect, DailyUsage, next_reset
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
# After a failure, leave Open-Meteo alone for this long.
PAUSE_SECONDS = {"source_unavailable": 30, "source_limit": 600}

# Open-Meteo also allows 600 calls a minute and 5,000 an hour. A place counts as 40, so two copies
# of the service that each wait this long stay below the first, and a meter keeps the second.
SECONDS_BETWEEN_PLACES = 8
HOURLY_CALLS = 4500
# About what the daily limit allows. More would only wait for tomorrow.
MAX_REQUESTS = 200
# How long a copy of the service has for one request before another may take it.
LEASE_SECONDS = 60
IDLE_SECONDS = 60

# Open-Meteo's day can start a little after ours. A refusal this early is about yesterday, and must
# not end today.
LATE_RESET = timedelta(minutes=5)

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
    "pending",  # Not read yet. It is on the list.
    "daily_limit",  # Not read yet, and today's allowance is used up.
    "source_unavailable",
    "source_limit",
    "storage_unavailable",
]

MESSAGES: dict[ClimateFailure, str] = {
    "unknown_place": "There is no place with this id.",
    "no_location": "The climate of this place is unknown: it is not one spot on the map.",
    "pending": "The climate of this place is not known yet. It is being looked up.",
    "daily_limit": "The climate of this place is not known yet. No more can be looked up today.",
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
    # Only with `daily_limit`: when places are read again.
    retry_at: datetime | None = None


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
        self._requested = asyncio.Event()

    async def get(self, place_id: str) -> ClimateResult:
        """Return the stored climate at once, or note that somebody wants it. This never waits for
        Open-Meteo, nor for the search for a large region's town."""
        return await self._result(self._stored_or_requested(place_id))

    async def read(self, place_id: str) -> ClimateResult:
        """Read the climate now unless it is stored. For commands: nobody is waiting."""
        return await self._result(self._read_now(place_id))

    async def _result(self, climate: Awaitable[Climate]) -> ClimateResult:
        try:
            return ClimateResult(status="ok", climate=await climate)
        except _Unknown as unknown:
            reason = unknown.reason
        except SourceError as error:
            logger.warning("climate source failed", extra={"detail": str(error)})
            reason = error.reason
        except psycopg.Error as error:
            logger.warning("climate storage failed", extra={"error_type": type(error).__name__})
            reason = "storage_unavailable"
        retry_at = next_reset(datetime.now(UTC)) if reason == "daily_limit" else None
        return ClimateResult(
            status="unavailable", reason=reason, message=MESSAGES[reason], retry_at=retry_at
        )

    async def _stored_or_requested(self, place_id: str) -> Climate:
        async with self._connect() as connection:
            if stored := await _load(connection, place_id):
                return stored
            reason = await _request(connection, place_id)
            if reason == "pending":
                self._requested.set()
            # A full list is usually the end of a day's allowance too, and then that is the reason.
            if reason in ("pending", "source_limit") and await self._day_is_used_up(connection):
                reason = "daily_limit"
        raise _Unknown(reason)

    async def _day_is_used_up(self, connection: psycopg.AsyncConnection) -> bool:
        """Whether today's allowance is too small for one more place."""
        row = await (
            await connection.execute(
                "SELECT amount FROM daily_usage WHERE day = %s AND meter = %s",
                (datetime.now(UTC).date(), METER),
            )
        ).fetchone()
        return (row[0] if row else 0) + CALLS_PER_PLACE > self._daily_calls

    async def _read_now(self, place_id: str) -> Climate:
        async with self._connect() as connection:
            if stored := await _load(connection, place_id):
                return stored
            place, spot = await find_spot(connection, place_id)
            spot_is_stored = await _load(connection, spot.place_id) is not None
        # No connection is held while Open-Meteo works on it.
        if not spot_is_stored:
            await self._read_spot(spot)
        async with self._connect() as connection:
            if place.id != spot.place_id:
                await _copy(connection, place.id, spot.place_id)
            if stored := await _load(connection, place_id):
                return stored
        raise SourceError("source_unavailable", "the place changed while its climate was read")

    async def _read_spot(self, spot: Spot, *, hourly: bool = False) -> None:
        if self._clock() < self._paused_until:
            raise SourceError(self._pause_reason, "waiting after an earlier failure")
        now = datetime.now(UTC)
        meters = {METER: (CALLS_PER_PLACE, self._daily_calls)}
        if hourly:
            meters[f"{METER}_hour_{now:%H}"] = (CALLS_PER_PLACE, HOURLY_CALLS)
        try:
            if await self._usage.take(now.date(), meters):
                raise SourceError("source_limit", "our own limit is reached")
            months = await fetch_year(self._http, self._url, spot.latitude, spot.longitude)
        except SourceError as error:
            self._paused_until = self._clock() + PAUSE_SECONDS[error.reason]
            self._pause_reason = error.reason
            if error.whole_day and now >= next_reset(now) - timedelta(days=1) + LATE_RESET:
                # Others behind our address use the same allowance, so our own count can be lower.
                await self._usage.exhaust(now.date(), METER, self._daily_calls)
            raise
        async with self._connect() as connection:
            await _store(connection, spot, months)

    async def fill_forever(self, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        """Read the requested climates one after the other, for the life of the process."""
        while True:
            self._requested.clear()
            pause: float = 0
            try:
                found = await self.fill_one()
                if found:
                    pause = SECONDS_BETWEEN_PLACES
            except SourceError as error:
                logger.warning("climate source failed", extra={"detail": str(error)})
                found, pause = True, PAUSE_SECONDS[error.reason]
            except psycopg.Error as error:
                # Also while the table is not there yet: the API creates it when it starts.
                kind = type(error).__name__
                logger.warning("climate requests failed", extra={"error_type": kind})
                found, pause = True, IDLE_SECONDS
            except Exception:
                logger.exception("reading a requested climate failed")
                found, pause = True, IDLE_SECONDS
            if found:
                await sleep(pause)
                continue
            # A request that another copy of the service left behind is found within a minute.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(IDLE_SECONDS):
                    await self._requested.wait()

    async def fill_one(self) -> bool:
        """Do one request. False when none is due. Raises SourceError when the source failed; the
        request then stays for later."""
        started = time.monotonic()
        async with self._connect() as connection:
            place_id = await _take_request(connection)
            if place_id is None:
                return False
            try:
                place, spot = await find_spot(connection, place_id)
            except _Unknown:
                await _note_no_location(connection, place_id)
                return True
            spot_is_stored = await _load(connection, spot.place_id) is not None
            if place.id != spot.place_id:
                # The town is a request of its own, so two copies of the service, or two regions
                # with the same town, never read it twice.
                if spot_is_stored:
                    await _copy(connection, place.id, spot.place_id)
                    await _finish_request(connection, place.id)
                else:
                    await _request(connection, spot.place_id)
                return True
        try:
            if not spot_is_stored:
                await self._read_spot(spot, hourly=True)
        except SourceError as error:
            if error.reason == "source_unavailable":
                async with self._connect() as connection:
                    await _postpone_request(connection, place_id)
            raise
        async with self._connect() as connection:
            await _finish_request(connection, place_id)
        seconds = round(time.monotonic() - started, 1)
        logger.info("climate read", extra={"place_id": place_id, "seconds": seconds})
        return True

    async def close(self) -> None:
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


async def _request(connection: psycopg.AsyncConnection, place_id: str) -> ClimateFailure:
    """Put a place on the list once, and say what the visitor gets instead of a climate."""
    row = await (
        await connection.execute(
            """SELECT p.kind, p.latitude IS NULL OR p.longitude IS NULL, r.no_location
               FROM places p LEFT JOIN climate_requests r ON r.place_id = p.id WHERE p.id = %s""",
            (place_id,),
        )
    ).fetchone()
    if row is None:
        return "unknown_place"
    kind, no_coordinates, no_location = row
    if no_location or kind in NO_CLIMATE_KINDS or (no_coordinates and kind not in LARGE_KINDS):
        return "no_location"
    if no_location is not None:
        return "pending"
    added = await connection.execute(
        """INSERT INTO climate_requests (place_id, requested_at, not_before)
           SELECT %s, now(), now()
           WHERE (SELECT count(*) FROM climate_requests WHERE NOT no_location) < %s
           ON CONFLICT (place_id) DO UPDATE SET place_id = excluded.place_id""",
        (place_id, MAX_REQUESTS),
    )
    return "pending" if added.rowcount else "source_limit"


async def _take_request(connection: psycopg.AsyncConnection) -> str | None:
    """Take the oldest request that is due. Others leave it alone for LEASE_SECONDS, and get it
    then if this process ended meanwhile."""
    # Whatever could not be read for a day is dropped. The next visitor asks again.
    await connection.execute(
        """DELETE FROM climate_requests
           WHERE NOT no_location AND requested_at < now() - interval '1 day'
              OR no_location AND requested_at < now() - interval '30 days'"""
    )
    row = await (
        await connection.execute(
            """UPDATE climate_requests SET not_before = now() + make_interval(secs => %s)
               WHERE place_id = (
                   SELECT place_id FROM climate_requests
                   WHERE NOT no_location AND not_before <= now()
                   ORDER BY requested_at, place_id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING place_id""",
            (LEASE_SECONDS,),
        )
    ).fetchone()
    return row[0] if row else None


async def _finish_request(connection: psycopg.AsyncConnection, place_id: str) -> None:
    await connection.execute("DELETE FROM climate_requests WHERE place_id = %s", (place_id,))


async def _postpone_request(connection: psycopg.AsyncConnection, place_id: str) -> None:
    """Try again after 1, 4, 16, 64, and 256 minutes: a place whose data has gaps would otherwise
    use up the daily limit."""
    await connection.execute(
        """UPDATE climate_requests SET failures = failures + 1,
               not_before = now() + make_interval(mins => power(4, least(failures, 5))::int)
           WHERE place_id = %s""",
        (place_id,),
    )


async def _note_no_location(connection: psycopg.AsyncConnection, place_id: str) -> None:
    await connection.execute(
        "UPDATE climate_requests SET no_location = TRUE WHERE place_id = %s", (place_id,)
    )


def fahrenheit(celsius: float) -> int:
    return round(celsius * 9 / 5 + 32)
