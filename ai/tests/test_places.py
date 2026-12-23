from dataclasses import replace

import pytest

from travelamulet_ai.wikivoyage.dump import Page
from travelamulet_ai.wikivoyage.places import Place, locate, read_place, skip_reason


def test_only_articles_are_kept(pages: dict[str, Page]) -> None:
    assert {title: skip_reason(page) for title, page in pages.items()} == {
        "Amsterdam/Jordaan": None,
        "Annapolis Valley": None,
        "Bauchi": None,
        "Djibouti": None,
        "Ko Lan": None,
        "Bombay": "redirect",
        "Georgia": "redirect",
        "Holland (disambiguation)": "disambiguation",
        "Main Page": "index or site page",
    }


@pytest.mark.parametrize(
    ("template", "kind"),
    [
        ("{{usablecity}}", "city"),
        ("{{Outlinecountry}}", "country"),
        ("{{guide ruralarea}}", "region"),
        ("{{extraregion}}", "region"),
        ("{{starDistrict}}", "district"),
        ("{{usablepark}}", "park"),
        ("{{guideitinerary}}", "itinerary"),
        ("{{startopic}}", "topic"),
        ("{{phrasebookguide}}{{outlinephrasebook}}", "other"),
        ("<!--{{usablecity}}-->", "other"),
    ],
)
def test_the_status_template_decides_the_kind(
    pages: dict[str, Page], template: str, kind: str
) -> None:
    assert read_place(replace(pages["Bauchi"], text=template)).kind == kind


def test_a_place_has_its_parent_and_address(pages: dict[str, Page]) -> None:
    text = "{{PartOfTopic|Food}}{{IsPartOf|north_America\u200e}}"
    place = read_place(replace(pages["Ko Lan"], text=text))

    assert place.parent_title == "North America"
    assert place.url == "https://en.wikivoyage.org/wiki/Ko_Lan"


def place(number: int, title: str, kind: str, parent: str | None) -> Place:
    return Place(number, title, kind, None, parent, 1)


def test_the_chain_gives_breadcrumb_and_country() -> None:
    places = {
        p.title: p
        for p in (
            place(1, "Europe", "continent", None),
            place(2, "Greece", "country", "Europe"),
            place(3, "Dodecanese", "region", "Hellas"),
            place(4, "Kalymnos", "city", "Dodecanese"),
            place(5, "Hawaii", "region", "Nowhere"),
            place(6, "Hilo", "city", "Hawaii"),
            place(7, "Loop A", "region", "Loop B"),
            place(8, "Loop B", "region", "Loop A"),
        )
    }
    at = locate(places, {"Hellas": "Greece"})

    assert at["Kalymnos"].breadcrumb == "Europe > Greece > Dodecanese > Kalymnos"
    assert (at["Kalymnos"].parent_id, at["Kalymnos"].country) == ("wv-3", "Greece")
    assert at["Europe"].country is None
    assert (at["Hilo"].breadcrumb, at["Hilo"].country) == ("Hawaii > Hilo", "United States")
    assert at["Loop A"].breadcrumb == "Loop B > Loop A"
