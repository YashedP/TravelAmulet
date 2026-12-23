import json
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import psycopg
import pytest

from travelamulet_ai.daily_usage import Connect, connector
from travelamulet_ai.tools.advisory import (
    DOMESTIC,
    AdvisoryTool,
    NoPlacesError,
    RefreshError,
    refresh,
)
from travelamulet_ai.tools.state_department import match, plain_text, read_entries, read_reason

pytestmark = pytest.mark.anyio

FIXTURES = Path(__file__).parent / "fixtures"
FEED = json.loads((FIXTURES / "travel_advisories.json").read_text())
COUNTRIES = json.loads((FIXTURES / "countries.json").read_text())


def entry(title: str, summary: str = "<p>x</p>", **changes: str) -> dict:
    return {
        "Title": title,
        "Link": "https://travel.state.gov/destination.xxx.html",
        "Summary": summary,
        "Published": "2026-07-06T20:00:00-04:00",
    } | changes


def titles_of(feed: list[dict]) -> dict[str, int]:
    entries, _ = read_entries(feed)
    return {country: e.level for country, e in match(entries, COUNTRIES).by_country.items()}


def test_the_whole_feed_finds_its_countries() -> None:
    entries, unreadable = read_entries(FEED)
    matched = match(entries, COUNTRIES)

    assert (len(FEED), unreadable, matched.unknown_names) == (218, [], [])
    assert len(matched.by_country) == 216
    # Every country in Wikivoyage that has no advisory. A new name here needs a look.
    assert set(COUNTRIES) - set(matched.by_country) - DOMESTIC == {
        "Abkhazia", "Akrotiri and Dhekelia", "Cook Islands", "Falkland Islands", "Faroe Islands",
        "Gibraltar", "Guernsey", "Isle of Man", "Jersey", "Mayotte", "Monaco", "Niue",
        "Northern Cyprus", "Palestinian territories", "Réunion",
        "Saint Helena, Ascension and Tristan da Cunha", "Saint Pierre and Miquelon", "San Marino",
        "Scattered Islands of the Indian Ocean", "Somaliland", "South Ossetia", "Transnistria",
        "Wallis and Futuna", "Western Sahara", "Île Amsterdam", "Île Saint-Paul",
    }  # fmt: skip


def test_names_that_differ_and_names_that_mislead() -> None:
    entries, _ = read_entries(FEED)
    found = {country: e.name for country, e in match(entries, COUNTRIES).by_country.items()}

    assert found["Myanmar"] == "Burma"
    assert found["Georgia (country)"] == "Georgia"
    assert found["Bahamas"] == "The Bahamas"
    assert found["Mexico"] == "Mexico"
    assert found["Côte d'Ivoire"] == "Côte d’Ivoire"
    assert found["Saba"] == found["Sint Eustatius"] == "Saba and Sint Eustatius"
    # Pairs that a looser match would mix up.
    for name in (
        "Niger", "Nigeria", "Guinea", "Guinea-Bissau", "Equatorial Guinea", "Dominica",
        "Dominican Republic", "North Korea", "South Korea", "Sudan", "South Sudan",
        "Democratic Republic of the Congo",
    ):  # fmt: skip
        assert found[name] == name
    assert found["Republic of the Congo"] == "Republic of Congo"


def test_a_new_name_is_reported_and_not_guessed() -> None:
    entries, _ = read_entries([entry("Nigeriana - Level 4: Do Not Travel")])
    matched = match(entries, COUNTRIES)

    assert (matched.unknown_names, matched.by_country) == (["Nigeriana"], {})


def test_two_entries_for_one_article() -> None:
    # Two sides of an island: the stricter one, in either order.
    sides = [
        entry("Sint Maarten - Level 1: Exercise Normal Precautions"),
        entry("French Saint Martin - Level 3: Reconsider Travel"),
    ]
    assert titles_of(sides) == titles_of(sides[::-1]) == {"Saint Martin": 3}
    # The same country twice: the newer one, although it is milder.
    versions = [
        entry("Tonga - Level 3: Reconsider Travel", Published="2024-01-01T00:00:00Z"),
        entry("Tonga - Level 1: Exercise Normal Precautions"),
    ]
    assert titles_of(versions) == titles_of(versions[::-1]) == {"Tonga": 1}


@pytest.mark.parametrize(
    "broken",
    [
        entry("France"),
        entry("France - Level 5: Run"),
        entry("France - Level 2: X", Link="https://evil.example/"),
        entry("France - Level 2: X", Published="yesterday"),
        entry("France - Level 2: X", Published="2026-07-06"),
        {"Title": "France - Level 2: X"},
        "France",
        None,
    ],
)
def test_an_unreadable_entry_does_not_spoil_the_others(broken: object) -> None:
    entries, unreadable = read_entries([broken, entry("Italy - Level 2: X")])
    assert ([e.name for e in entries], len(unreadable)) == (["Italy"], 1)


def test_the_summary_becomes_plain_text() -> None:
    text = plain_text(
        "Reconsider travel<p>to&nbsp;<b>Oman </b>due to <b>crime</b>.</p>\u200b<script>x()</script>"
        "<ul><li>One <a href='http://internal.sbu/'>link</a></li><li>Two</li></ul><p> </p>"
    )
    assert text == "Reconsider travel to Oman due to crime.\nOne link\nTwo"

    entries, _ = read_entries(FEED)
    assert not any("<" in e.summary or "&nbsp" in e.summary for e in entries)


def test_the_reason_is_what_the_first_sentence_says() -> None:
    entries, _ = read_entries(FEED)
    reasons = {e.name: e.reason for e in entries}

    assert reasons["India"] == "crime and terrorism"
    assert reasons["Turkey"] == "terrorism, armed conflict, and arbitrary detentions"
    assert reasons["Iran"].endswith("arbitrary arrest of U.S. citizens, and wrongful detention")
    assert reasons["Liberia"] is None  # Its text names no cause.
    assert reasons["Japan"] is None  # Level 1.
    assert read_reason("Be careful.\nDo not travel to the north due to crime.") is None
    assert read_reason(f"Do not travel due to {'x' * 300}.") is None


def serve(answer: httpx2.Response | Exception) -> httpx2.AsyncClient:
    def handle(_: httpx2.Request) -> httpx2.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx2.AsyncClient(transport=httpx2.MockTransport(handle))


@pytest.fixture
def places(database: psycopg.Connection) -> None:
    rows = [(country, "country", country, f"World > {country}") for country in COUNTRIES]
    rows += [
        ("Paris", "city", "France", "Europe > France > Paris"),
        ("Bethlehem", "city", "Palestinian territories",
         "Asia > Palestinian territories > West Bank > Bethlehem"),
        ("Vinson Massif", "park", None, "Antarctica > Vinson Massif"),
        ("Atlanta", "city", "United States", "North America > United States > Georgia > Atlanta"),
        ("Scandinavia", "region", None, "Europe > Scandinavia"),
    ]  # fmt: skip
    for number, (title, kind, country, breadcrumb) in enumerate(rows):
        database.execute(
            """INSERT INTO places (id, page_id, title, url, kind, country, breadcrumb)
               VALUES (%s, %s, %s, '', %s, %s, %s)""",
            (title, number, title, kind, country, breadcrumb),
        )


@pytest.mark.usefixtures("places")
async def test_a_refresh_and_what_places_get(connect: Connect) -> None:
    tool = AdvisoryTool(connect, stale_hours=72)
    assert (await tool.get("Paris")).reason == "not_loaded"

    http = serve(httpx2.Response(200, json=FEED))
    dry = await refresh(connect, http, "https://feed.example", apply=False)
    assert (dry.written, (await tool.get("Paris")).reason) == (0, "not_loaded")
    done = await refresh(connect, http, "https://feed.example", apply=True)
    assert done.written == 216

    paris = (await tool.get("Paris")).advisory
    assert (paris.country, paris.level, paris.reason) == ("France", 2, "terrorism and unrest")
    assert paris.label == "Exercise Increased Caution"
    assert (paris.stale, paris.age_hours) == (False, 0)
    # "2026-07-06T20:00:00-04:00" in the feed is 7 July on the department's page.
    thailand = (await tool.get("Thailand")).advisory
    assert thailand.issued_at == datetime(2026, 7, 7, tzinfo=UTC)
    assert thailand.url.startswith("https://travel.state.gov/")

    levels = {
        id_: (result.advisory.country, result.advisory.level) if result.advisory else result.reason
        for id_ in (
            "Bethlehem", "Palestinian territories", "Vinson Massif", "Atlanta", "Puerto Rico",
            "Gibraltar", "Scandinavia", "nowhere",
        )
        if (result := await tool.get(id_))
    }  # fmt: skip
    assert levels == {
        "Bethlehem": ("West Bank", 3),
        "Palestinian territories": ("Gaza Strip", 4),
        "Vinson Massif": ("Antarctica", 2),
        "Atlanta": "domestic",
        "Puerto Rico": "domestic",
        "Gibraltar": "none_found",
        "Scandinavia": "no_country",
        "nowhere": "unknown_place",
    }


def without(names: set[str]) -> list[dict]:
    return [e for e in deepcopy(FEED) if e["Title"].split(" - ")[0] not in names]


@pytest.mark.usefixtures("places")
@pytest.mark.parametrize(
    "answer",
    [
        lambda: httpx2.Response(503),
        lambda: httpx2.Response(200, text="<html>Please wait</html>"),
        lambda: httpx2.Response(200, json={"error": "x"}),
        lambda: httpx2.Response(200, json=[]),
        lambda: httpx2.Response(200, json=FEED[:100]),
        lambda: httpx2.ReadTimeout("slow"),
    ],
)
async def test_a_failed_refresh_keeps_what_was_there(
    connect: Connect, answer: Callable[[], httpx2.Response | Exception]
) -> None:
    await refresh(connect, serve(httpx2.Response(200, json=FEED)), "https://f.example", apply=True)
    with pytest.raises(RefreshError):
        await refresh(connect, serve(answer()), "https://f.example", apply=True)

    in_four_days = AdvisoryTool(connect, 72, lambda: datetime.now(UTC) + timedelta(days=4))
    advisory = (await in_four_days.get("Paris")).advisory
    assert (advisory.level, advisory.stale) == (2, True)
    assert advisory.age_hours == pytest.approx(96, abs=0.2)


@pytest.mark.usefixtures("places")
async def test_a_country_that_leaves_the_feed_keeps_its_row_and_ages(
    connect: Connect, database: psycopg.Connection
) -> None:
    await refresh(connect, serve(httpx2.Response(200, json=FEED)), "https://f.example", apply=True)
    database.execute("UPDATE travel_advisories SET checked_at = now() - interval '5 days'")
    feed = without({"France"})
    done = await refresh(
        connect, serve(httpx2.Response(200, json=feed)), "https://f.example", apply=True
    )

    assert "France" in done.countries_without
    tool = AdvisoryTool(connect, 72)
    assert (await tool.get("Paris")).advisory.stale
    assert not (await tool.get("Italy")).advisory.stale


async def test_without_places_nothing_is_matched(connect: Connect) -> None:
    with pytest.raises(NoPlacesError):
        await refresh(
            connect, serve(httpx2.Response(200, json=FEED)), "https://f.example", apply=True
        )


async def test_without_a_database_the_advisory_is_unknown() -> None:
    assert (await AdvisoryTool(connector(""), 72).get("Paris")).reason == "storage_unavailable"
