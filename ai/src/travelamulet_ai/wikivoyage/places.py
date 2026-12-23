"""What kind of place an article describes, and where it sits in the world."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

from travelamulet_ai.wikivoyage.dump import Page

# Every article ends in a status template such as {{usablecity}}: a quality and an article type.
KIND_BY_ARTICLE_TYPE = {
    "continent": "continent",
    "country": "country",
    "region": "region",
    "ruralarea": "region",
    "city": "city",
    "district": "district",
    "park": "park",
    "itinerary": "itinerary",
    "topic": "topic",
    "event": "topic",
    "airport": "other",
    "station": "other",
    "diveguide": "other",
    "phrasebook": "other",
}

# Wikivoyage files these under a continent or a group of islands, with no country above them.
COUNTRY_OF_TERRITORY = {
    title: title
    for title in (
        "American Samoa",
        "Anguilla",
        "Bermuda",
        "Bonaire",
        "British Virgin Islands",
        "Cayman Islands",
        "Curaçao",
        "French Guiana",
        "Gibraltar",
        "Guadeloupe",
        "Guernsey",
        "Isle of Man",
        "Jersey",
        "Martinique",
        "Mayotte",
        "Montserrat",
        "New Caledonia",
        "Puerto Rico",
        "Réunion",
        "Saba",
        "Saint Pierre and Miquelon",
        "Saint-Barthélemy",
        "Turks and Caicos Islands",
        "U.S. Virgin Islands",
    )
} | {"Easter Island": "Chile", "Hawaii": "United States", "Spanish North Africa": "Spain"}

_STATUS = re.compile(
    r"\{\{\s*((?:stub|outline|use?able|guide|star|informative)[ _]?"
    rf"({'|'.join(KIND_BY_ARTICLE_TYPE)}))\s*[|}}]",
    re.IGNORECASE,
)
_EXTRA_REGION = re.compile(r"\{\{\s*extraregion\s*[|}]", re.IGNORECASE)
_DISAMBIGUATION = re.compile(r"\{\{\s*(?:disamb|disambig|disambiguation|dab)\s*[|}]", re.IGNORECASE)
_INDEX_PAGE = re.compile(r"\{\{\s*title-index page\s*[|}]", re.IGNORECASE)
_SITE_PAGE = re.compile(
    r"Main Page(/.*)?|Trip Planner|Travel topics/tabheader|.+/(sandbox\d*|Gallery|Table)",
    re.IGNORECASE,
)
_PARENT = re.compile(
    r"\{\{\s*(ispartof|isin|partoftopic|partofitinerary|partofphrasebook|partofevent)"
    r"\s*\|([^|{}]*)",
    re.IGNORECASE,
)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Left-to-right marks and the like, which editors paste into titles without seeing them.
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")


@dataclass(frozen=True, slots=True)
class Place:
    """An article's own facts, before its place in the hierarchy is known."""

    page_id: int
    title: str
    kind: str
    status_template: str | None
    parent_title: str | None
    revision_id: int

    @property
    def id(self) -> str:
        return place_id(self.page_id)

    @property
    def url(self) -> str:
        return "https://en.wikivoyage.org/wiki/" + quote(self.title.replace(" ", "_"), safe="/:(),")


@dataclass(frozen=True, slots=True)
class Location:
    """A place's position in the hierarchy."""

    parent_id: str | None
    country: str | None
    breadcrumb: str


def place_id(page_id: int) -> str:
    return f"wv-{page_id}"


def normalize_title(title: str) -> str:
    """Spell a title the way MediaWiki stores it."""
    title = " ".join(_INVISIBLE.sub("", title).replace("_", " ").split())
    return title[:1].upper() + title[1:]


def skip_reason(page: Page) -> str | None:
    """Say why a page is not an article to search, or None for one that is."""
    if page.namespace != 0:
        return "not an article"
    if page.redirect is not None:
        return "redirect"
    if page.model != "wikitext":
        return "not wikitext"
    if _DISAMBIGUATION.search(page.text):
        return "disambiguation"
    if _INDEX_PAGE.search(page.text) or _SITE_PAGE.fullmatch(page.title):
        return "index or site page"
    return None


def read_place(page: Page) -> Place:
    text = _COMMENT.sub("", page.text)
    status = _STATUS.search(text)
    if status:
        kind = KIND_BY_ARTICLE_TYPE[status[2].lower()]
        template = re.sub(r"[ _]", "", status[1]).lower().replace("useable", "usable")
    elif _EXTRA_REGION.search(text):
        kind, template = "region", "extraregion"
    else:
        kind, template = "other", None

    # {{IsPartOf}} is the geographical parent, so it wins over a topic's or an itinerary's.
    parents = sorted(
        _PARENT.findall(text), key=lambda found: found[0].lower() not in ("ispartof", "isin")
    )
    parent = normalize_title(parents[0][1]) if parents else ""
    return Place(page.page_id, page.title, kind, template, parent or None, page.revision_id)


def locate(
    places: Mapping[str, Place], redirects: Mapping[str, str] | None = None
) -> dict[str, Location]:
    """Work out each place's parent, country, and breadcrumb. Both mappings are keyed by title."""
    redirects = redirects or {}

    def parent_of(place: Place) -> Place | None:
        title = place.parent_title
        if title is None:
            return None
        return places.get(title) or places.get(redirects.get(title, ""))

    located = {}
    for title, place in places.items():
        chain = [place]
        seen = {place.page_id}
        while (parent := parent_of(chain[-1])) and parent.page_id not in seen:
            chain.append(parent)
            seen.add(parent.page_id)

        country = next((country for p in chain if (country := _country_named_by(p))), None)
        located[title] = Location(
            parent_id=chain[1].id if len(chain) > 1 else None,
            country=country,
            breadcrumb=" > ".join(p.title for p in reversed(chain)),
        )
    return located


def _country_named_by(place: Place) -> str | None:
    return place.title if place.kind == "country" else COUNTRY_OF_TERRITORY.get(place.title)
