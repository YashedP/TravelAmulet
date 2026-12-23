import asyncio
import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

import httpx2
import psycopg
import pytest

from travelamulet_ai.daily_usage import Connect, connector
from travelamulet_ai.tools.climate import METER, PAUSE_SECONDS, ClimateTool, fahrenheit
from travelamulet_ai.tools.open_meteo import CALLS_PER_PLACE, SourceError, summarize

pytestmark = pytest.mark.anyio

RECORDED = json.loads((Path(__file__).parent / "fixtures/open_meteo.json").read_text())


@pytest.fixture
def places(database: psycopg.Connection) -> None:
    """A country with two towns; the capital has the longer guide thanks to its district."""
    rows = [
        # id, title, kind, parent, country, latitude, longitude, words of its guide
        ("wv-1", "Europe", "continent", None, None, 50, 10, 10),
        ("wv-2", "Greece", "country", "wv-1", "Greece", 39, 22, 500),
        ("wv-3", "Dodecanese", "region", "wv-2", "Greece", None, None, 100),
        ("wv-4", "Pothia", "city", "wv-3", "Greece", 36.95, 26.98, 200),
        ("wv-5", "Athens", "city", "wv-2", "Greece", 37.98, 23.73, 150),
        ("wv-6", "Athens/Plaka", "district", "wv-5", "Greece", 37.97, 23.73, 100),
        ("wv-7", "Nowhere", "city", "wv-2", "Greece", None, None, 900),
        ("wv-8", "Empty Hills", "region", "wv-2", "Greece", 40, 21, 5),
        ("wv-9", "Lost Region", "region", "wv-2", "Greece", None, None, 5),
        ("wv-10", "Hiking", "topic", None, None, 1, 1, 5),
    ]
    for number, (id_, title, kind, parent, country, lat, long, words) in enumerate(rows, 1):
        database.execute(
            """INSERT INTO places (id, page_id, title, url, kind, parent_id, country, breadcrumb,
                   latitude, longitude) VALUES (%s, %s, %s, '', %s, %s, %s, %s, %s, %s)""",
            (id_, number, title, kind, parent, country, title, lat, long),
        )
        database.execute(
            "INSERT INTO article_versions VALUES (%s, 1, now(), now(), '')",
            (id_,),
        )
        database.execute(
            """INSERT INTO passages (id, place_id, revision_id, ordinal, title, breadcrumb,
                   section_path, text, token_count, content_hash)
               VALUES (gen_random_uuid(), %s, 1, 0, '', '', '', '', %s, '')""",
            (id_, words),
        )


class Source:
    """Open-Meteo, answering with the recorded reply unless told otherwise."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.answer: Callable[[], httpx2.Response] = lambda: httpx2.Response(200, json=RECORDED)
        self.delay = 0.0
        self.time = 0.0

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        await asyncio.sleep(self.delay)
        return self.answer()

    def tool(self, connect: Connect, daily_calls: int = 9000) -> ClimateTool:
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle))
        return ClimateTool(connect, http, "https://meteo.example", daily_calls, lambda: self.time)


@pytest.fixture
def source() -> Source:
    return Source()


def test_daily_values_become_twelve_months() -> None:
    months = summarize(RECORDED)

    assert len(months) == 12
    # Counted by hand from the recorded days of January 2021 to 2025.
    days = RECORDED["daily"]
    january = [i for i, day in enumerate(days["time"]) if day[5:7] == "01"]
    highs = [days["temperature_2m_max"][i] for i in january]
    wet = [i for i in january if days["precipitation_sum"][i] >= 1]
    assert len(january) == 155
    assert months[0].high_c == round(sum(highs) / 155, 1)
    assert months[0].wet_days == round(len(wet) / 5)
    # Kalymnos: a dry, hot July and a mild, wet January.
    assert (months[6].wet_days, months[0].wet_days > 7) == (0, True)
    assert months[6].low_c > months[0].high_c


def test_a_wet_day_has_a_millimetre() -> None:
    body = deepcopy(RECORDED)
    count = len(body["daily"]["time"])
    body["daily"]["precipitation_sum"] = [1.0] * count
    assert [m.wet_days for m in summarize(body)] == [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    body["daily"]["precipitation_sum"] = [0.9] * count
    assert {m.wet_days for m in summarize(body)} == {0}


def without_days(count: int) -> dict:
    body = deepcopy(RECORDED)
    body["daily"]["temperature_2m_max"][:count] = [None] * count
    return body


def test_a_few_missing_days_are_fine_and_a_gap_is_not() -> None:
    assert len(summarize(without_days(3))) == 12
    with pytest.raises(SourceError, match="gaps"):
        summarize(without_days(31))


@pytest.mark.parametrize(
    "change",
    [
        {"daily": {}},
        {"daily": None},
        {"daily": RECORDED["daily"] | {"temperature_2m_min": [1.0]}},
        {"daily": RECORDED["daily"] | {"temperature_2m_max": ["hot"] * 1826}},
        {"daily": RECORDED["daily"] | {"temperature_2m_max": [300.0] * 1826}},
        {"daily_units": RECORDED["daily_units"] | {"temperature_2m_max": "°F"}},
    ],
)
def test_a_reply_in_another_form_is_no_climate(change: dict) -> None:
    with pytest.raises(SourceError):
        summarize(RECORDED | change)


def test_fahrenheit() -> None:
    assert [fahrenheit(c) for c in (0, 100, -40, 22.2)] == [32, 212, -40, 72]


@pytest.mark.usefixtures("places")
async def test_a_town_is_read_once_and_then_stored(
    connect: Connect, source: Source, database: psycopg.Connection
) -> None:
    tool = source.tool(connect)
    first = await tool.get("wv-4")
    second = await source.tool(connect).get("wv-4")

    assert first == second
    climate = first.climate
    assert (first.status, climate.place, climate.at) == ("ok", "Pothia", None)
    assert (climate.first_year, climate.last_year) == (2021, 2025)
    assert [m.month for m in climate.months] == list(range(1, 13))
    assert climate.months[0].high_f == fahrenheit(climate.months[0].high_c)
    (request,) = source.requests
    assert request.url.params["latitude"] == "36.95"
    assert request.url.params["start_date"] == "2021-01-01"
    assert database.execute("SELECT meter, amount FROM daily_usage").fetchall() == [
        (METER, CALLS_PER_PLACE)
    ]


@pytest.mark.usefixtures("places")
async def test_large_places_are_read_at_their_most_described_town(
    connect: Connect, source: Source
) -> None:
    tool = source.tool(connect)
    country, region, hills = [await tool.get(id_) for id_ in ("wv-2", "wv-3", "wv-8")]

    assert (country.climate.at, country.climate.spot_place_id) == ("Athens", "wv-5")
    assert region.climate.at == "Pothia"
    assert hills.climate.at == "Empty Hills"  # No town: its own coordinates.
    assert len(source.requests) == 3
    # The town's climate was stored along the way.
    assert (await tool.get("wv-5")).climate.at is None
    assert len(source.requests) == 3


@pytest.mark.usefixtures("places")
@pytest.mark.parametrize(
    ("place", "reason"),
    [
        ("wv-404", "unknown_place"),
        ("wv-1", "no_location"),
        ("wv-7", "no_location"),
        ("wv-9", "no_location"),
        ("wv-10", "no_location"),
    ],
)
async def test_places_without_one_spot(
    connect: Connect, source: Source, place: str, reason: str
) -> None:
    result = await source.tool(connect).get(place)

    assert (result.status, result.reason, result.climate) == ("unavailable", reason, None)
    assert result.message
    assert source.requests == []


@pytest.mark.usefixtures("places")
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (lambda: httpx2.Response(429, json={"error": True}), "source_limit"),
        (lambda: httpx2.Response(500), "source_unavailable"),
        (lambda: httpx2.Response(200, text="<html>"), "source_unavailable"),
        (lambda: httpx2.Response(200, json=[]), "source_unavailable"),
        (lambda: httpx2.Response(200, json=without_days(200)), "source_unavailable"),
    ],
)
async def test_a_failure_is_reported_stored_nowhere_and_followed_by_a_pause(
    connect: Connect,
    source: Source,
    database: psycopg.Connection,
    answer: Callable[[], httpx2.Response],
    reason: str,
) -> None:
    tool = source.tool(connect)
    working, source.answer = source.answer, answer
    result = await tool.get("wv-4")
    assert (result.status, result.reason, result.climate) == ("unavailable", reason, None)
    assert database.execute("SELECT count(*) FROM place_climates").fetchone() == (0,)

    source.answer = working
    assert (await tool.get("wv-5")).reason == reason
    assert len(source.requests) == 1
    source.time += PAUSE_SECONDS[reason]
    assert (await tool.get("wv-5")).status == "ok"


@pytest.mark.usefixtures("places")
async def test_a_timeout_is_a_failure(connect: Connect, source: Source) -> None:
    def slow() -> httpx2.Response:
        raise httpx2.ReadTimeout("slow")

    source.answer = slow
    assert (await source.tool(connect).get("wv-4")).reason == "source_unavailable"


@pytest.mark.usefixtures("places")
async def test_our_own_daily_limit_stops_before_the_sources(
    connect: Connect, source: Source
) -> None:
    tool = source.tool(connect, daily_calls=CALLS_PER_PLACE)
    assert (await tool.get("wv-4")).status == "ok"
    assert (await tool.get("wv-5")).reason == "source_limit"
    assert (await tool.get("wv-4")).status == "ok"
    assert len(source.requests) == 1


@pytest.mark.usefixtures("places")
async def test_visitors_who_come_together_share_one_request(
    connect: Connect, source: Source
) -> None:
    source.delay = 0.05
    tool = source.tool(connect)
    results = await asyncio.gather(*(tool.get(id_) for id_ in ["wv-5", "wv-2", "wv-5"]))

    assert [r.status for r in results] == ["ok"] * 3
    assert len(source.requests) == 1


@pytest.mark.usefixtures("places")
async def test_a_visitor_who_leaves_does_not_waste_the_request(
    connect: Connect, source: Source
) -> None:
    source.delay = 0.05
    tool = source.tool(connect)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.04):
            await tool.get("wv-4")
    await asyncio.sleep(0.2)
    assert (await tool.get("wv-4")).status == "ok"
    assert len(source.requests) <= 1


@pytest.mark.usefixtures("places")
async def test_corrected_coordinates_are_read_again(
    connect: Connect, source: Source, database: psycopg.Connection
) -> None:
    tool = source.tool(connect)
    await tool.get("wv-2")
    database.execute("UPDATE places SET latitude = latitude + 0.01 WHERE id = 'wv-5'")
    await tool.get("wv-2")
    assert len(source.requests) == 1

    database.execute("UPDATE places SET latitude = latitude + 1 WHERE id = 'wv-5'")
    assert (await tool.get("wv-2")).climate.at == "Athens"
    assert source.requests[1].url.params["latitude"] == "38.99"


async def test_without_a_database_the_climate_is_unknown(source: Source) -> None:
    assert (await source.tool(connector("")).get("wv-4")).reason == "storage_unavailable"
