import pytest

from travelamulet_ai.wikivoyage.clean import clean
from travelamulet_ai.wikivoyage.dump import Page


def text_of(wikitext: str) -> str:
    return "\n".join(line for section in clean(wikitext).sections for line in section.lines)


def lines_under(page: Page, *path: str) -> list[str]:
    return next(s.lines for s in clean(page.text).sections if s.path == path)


def test_a_city_keeps_its_listings_as_sentences(pages: dict[str, Page]) -> None:
    buy = lines_under(pages["Bauchi"], "Buy")

    assert "- MRS supermarket, Jos Rd. In-store shopping. Hours: Daily 8AM-6PM." in buy
    sleep = lines_under(pages["Bauchi"], "Sleep")
    assert sleep[1].endswith("airport shuttle. Price: Queens (₦ 19,800), Suite (₦ 25,000).")


def test_a_climate_chart_becomes_a_sentence(pages: dict[str, Page]) -> None:
    (climate,) = [
        line
        for section in clean(pages["Bauchi"].text).sections
        for line in section.lines
        if line.startswith("Climate in Bauchi")
    ]
    assert "Jan 14.2 to 30.9°C, 0.1 mm; Feb" in climate


def test_table_rows_name_their_columns(pages: dict[str, Page]) -> None:
    assert lines_under(pages["Ko Lan"], "Get in")[:3] == [
        "- Ferry Schedule",
        "- From Pattaya: 07:00; From Ko Lan: 06:30",
        "- From Pattaya: 10:00; From Ko Lan: 07:30",
    ]


@pytest.mark.parametrize(
    "title", ["Bauchi", "Djibouti", "Annapolis Valley", "Amsterdam/Jordaan", "Ko Lan"]
)
def test_no_markup_is_left(pages: dict[str, Page], title: str) -> None:
    text = text_of(pages[title].text)

    assert len(text) > 2000
    for mark in ("{{", "}}", "[[", "]]", "{|", "|}", "'''", "<", "http", "lat=", "File:", "&nbsp;"):
        assert mark not in text


def test_coordinates_come_from_geo_and_else_from_the_listings() -> None:
    listings = (
        "{{see|name=A|lat=10|long=20}} {{do|name=B|lat=12|long=24}} {{eat|name=C|lat=|long=}}"
    )

    own = clean(listings + "{{geo|1.5|-2.5|zoom=12}}")
    assert (own.latitude, own.longitude) == (1.5, -2.5)
    middle = clean(listings)
    assert (middle.latitude, middle.longitude) == (11, 22)
    unknown = clean("{{geo|||zoom=8}}")
    assert (unknown.latitude, unknown.longitude) == (None, None)


@pytest.mark.parametrize(
    ("wikitext", "text"),
    [
        ("[[Paris|the capital]] and [[Lyon]]", "the capital and Lyon"),
        ("[[Lyon#Eat]] or [[#Sleep]]", "Lyon (Eat) or Sleep"),
        ("[[File:A.jpg|thumb|A [[cat]]]]Text[[de:Paris]][[Category:X]]", "Text"),
        ("See [http://a.example the site] or http://b.example", "See the site or"),
        ("Fine<ref>Source</ref><!-- hidden -->.", "Fine."),
        ("A {{km|5}} walk, {{convert|30|-|40|km|mi}} off", "A 5 km walk, 30-40 km off"),
        ("It costs {{EUR|5}} or {{THB|200}}", "It costs €5 or THB 200"),
        ("Closed {{dead link|date=May 2020}}{{someunknown|words}}now", "Closed now"),
        ("{{warningbox|Avoid the border.|lastedit=2026-01-01}}", "Warning: Avoid the border."),
        ("{{marker|type=city|name=[[Pothia]]|lat=1|long=2}} – a port", "Pothia – a port"),
        ("-5°C at night\n* one\n** two\n: three", "-5°C at night\n- one\n- two\nthree"),
        ("{{frac|1|2}} hour at {{time|8AM|5PM}}", "1/2 hour at 8AM–5PM"),
    ],
)
def test_wikitext_becomes_plain_text(wikitext: str, text: str) -> None:
    assert text_of(wikitext) == text


def test_headings_make_paths() -> None:
    article = clean(
        "Lead\n==See==\n===[[Museums]]===\nM\n====Art====\nA\n===Parks===\nP\n==Eat==\nE"
    )

    assert [section.path for section in article.sections] == [
        (),
        ("See", "Museums"),
        ("See", "Museums", "Art"),
        ("See", "Parks"),
        ("Eat",),
    ]
