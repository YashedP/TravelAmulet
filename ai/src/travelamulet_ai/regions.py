"""From the names people use to the places search can be limited to."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

import psycopg

from travelamulet_ai.search.filters import GROUPS

# How people write a region, and the title of the article or the group that means it.
ALIASES = {
    "adriatic": "Mediterranean Sea",
    "african": "Africa",
    "alaskan": "Alaska",
    "america": "United States",
    "asian": "Asia",
    "aussie": "Australia",
    "baltic": "Baltic states",
    "baltics": "Baltic states",
    "balkan": "Balkans",
    "britain": "United Kingdom",
    "burma": "Myanmar",
    "canaries": "Canary Islands",
    "caribbean islands": "Caribbean",
    "central american": "Central America",
    "czechia": "Czech Republic",
    "eastern africa": "East Africa",
    "eastern european": "Eastern Europe",
    "emirates": "United Arab Emirates",
    "european": "Europe",
    "galapagos": "Galapagos Islands",
    "great britain": "United Kingdom",
    "gulf states": "Arabian Peninsula",
    "himalaya": "Himalayas",
    "himalayan": "Himalayas",
    "holland": "Netherlands",
    "ivory coast": "Côte d'Ivoire",
    "korea": "South Korea",
    "latam": "Latin America",
    "latin american": "Latin America",
    "med": "Mediterranean Sea",
    "mediterranean": "Mediterranean Sea",
    "middle eastern": "Middle East",
    "near east": "Middle East",
    "nordic": "Nordic countries",
    "nordics": "Nordic countries",
    "north african": "North Africa",
    "north american": "North America",
    "northern africa": "North Africa",
    "pacific": "Oceania",
    "pacific islands": "Oceania",
    "scandinavian": "Scandinavia",
    "se asia": "Southeast Asia",
    "s e asia": "Southeast Asia",
    "south american": "South America",
    "south asian": "South Asia",
    "south east asia": "Southeast Asia",
    "south eastern asia": "Southeast Asia",
    "southeast asian": "Southeast Asia",
    "southeastern asia": "Southeast Asia",
    "south pacific": "Oceania",
    "states": "United States",
    "swiss": "Switzerland",
    "the gambia": "Gambia",
    "uae": "United Arab Emirates",
    "uk": "United Kingdom",
    "us": "United States",
    "usa": "United States",
}

# Articles whose names are ordinary words or cover the whole world: never a limit.
NOT_A_LIMIT = frozenset(
    {"americas", "arctic", "eurasia", "islands", "north sea", "the west", "tropics", "west"}
)
# "Central" and "Coast" are regions of many countries. Alone they name none of them.
GENERIC = frozenset(
    (
        *("north", "south", "east", "west", "central", "center", "centre", "interior", "coast"),
        *("northern", "southern", "eastern", "western", "highlands", "lowlands", "midlands"),
        *("northeast", "northwest", "southeast", "southwest"),
    )
)
# "us" is a pronoun more often than a country, so it counts in capitals only, and "my US insurance"
# is not about going there.
CAPITALS_ONLY = frozenset({"us"})
ALSO_ADJECTIVES = frozenset({"us", "uk", "swiss", "american"})
MONTHS_AND_SEASONS = frozenset(
    (
        *("january", "february", "march", "april", "may", "june", "july", "august"),
        *("september", "october", "november", "december", "spring", "summer", "autumn"),
        *("fall", "winter", "christmas", "easter"),
    )
)

_KIND_ORDER = {"continent": 0, "country": 1, "region": 2, "city": 3, "park": 4, "district": 5}
_WORD = re.compile(r"[^\W_]+(?:['’.][^\W_]+)*")
_LONGEST_NAME = 6
# A wide region needs this many places below it to be worth looking for in lower case.
_WIDE = 5
# A region with fewer places below it has an article and no hierarchy.
_HOLLOW = 3

_SHORTEST_MISSPELLED = 5
_TWO_MISTAKES = 9

# Words before a name that say "not there" and "I am only coming from there".
_NOT = re.compile(
    r"\b(?:not|no|never|except(?:\s+for)?|excluding|outside(?:\s+of)?|avoid(?:ing)?|without"
    r"|(?:anywhere|everywhere|anything|nothing)\s+but|other\s+than|rather\s+than|instead\s+of"
    r"|besides|isn['’]?t|aren['’]?t|than|like|unlike|poor\s+man['’]s|alternatives?\s+to"
    r"|(?:sick|tired)\s+of|done\s+with)"
    r"(?:\s+(?:in|to|the|a|an|for|on|really|just|even|is|crowded|touristy|busy))*\s*$",
    re.IGNORECASE,
)
_LIKE = re.compile(r"\b(?<!un)like(?:\s+(?:in|the))*\s*$", re.IGNORECASE)
_FROM = re.compile(
    r"\b(?:from|leaving|escap(?:e|ing)|departing|live\s+in|living\s+in|based\s+in|left)"
    r"(?:\s+(?:the|a|an|my|our|home|in|grey|gray|cold|rainy))*\s*$",
    re.IGNORECASE,
)
_INSIDE = re.compile(
    r"\b(?:in|inside|within|across|around|through|throughout|of|to|on|visit(?:ing)?|explor(?:e|ing)"
    r"|incl|including)(?:\s+(?:the|a|an|central|rural|all|northern|southern|eastern|western))*"
    r"\s*[.]?\s*$",
    re.IGNORECASE,
)
# What may stand between two names of one list: "not Tokyo, Kyoto or Osaka".
_JOINS = re.compile(r"\s*(?:,|/|&|\+|and|or|nor|,\s*(?:and|or|nor))?\s*(?:the\s+)?", re.IGNORECASE)
# "East or Southeast Asia", "central and eastern Europe"
_SHARED = re.compile(
    r"\b(?<!middle )(?<!near )(?<!far )"
    r"(north|south|east|west|central|southeast|southern|northern|eastern|western)"
    r"\s*(?:,|/|or|and|&)\s*(?:(?:north|south|east|west|central|southeast)(?:ern)?)\s+"
    r"(africa|america|asia|europe)\b",
    re.IGNORECASE,
)
_PRICES = re.compile(r"\s*(?:['’]s)?\s+(?:is\s+(?:too|so)|prices?|costs?|crowds)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Region:
    id: str
    title: str
    kind: str
    parent: str | None  # The parent's title.
    places: int  # Below it, at any depth.


@dataclass(frozen=True, slots=True)
class Mention:
    """A region named in a question. `start` and `end` are offsets into the question."""

    title: str
    start: int
    end: int
    role: Literal["in", "out", "origin"]


def normalize(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name.casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(_WORD.findall(plain.replace("’", "'").replace(".", "")))


class Regions:
    """All places by name. Built once from `places` and then only read."""

    def __init__(self, rows: Iterable[tuple[str, str, str, str | None]]) -> None:
        """`rows` are id, title, kind, and parent id."""
        places = {row[0]: row for row in rows}
        below: dict[str, int] = defaultdict(int)
        for place in places.values():
            seen = {place[0]}
            parent = place[3]
            while parent in places and parent not in seen:
                below[parent] += 1
                seen.add(parent)
                parent = places[parent][3]
        self._by_title: dict[str, Region] = {}
        self._by_name: dict[str, list[Region]] = defaultdict(list)
        for id_, title, kind, parent_id in places.values():
            if kind not in _KIND_ORDER:
                continue
            parent_title = places[parent_id][1] if parent_id in places else None
            region = Region(id_, title, kind, parent_title, below[id_])
            self._by_title[title] = region
            for name in {normalize(title), normalize(re.sub(r"\s*\(.*\)$", "", title))} - GENERIC:
                self._by_name[name].append(region)
        for found in self._by_name.values():
            # A country before a state of the same name, Tokyo before "Tokyo (prefecture)", and a
            # city before a hamlet.
            found.sort(
                key=lambda r: (
                    r.kind not in ("continent", "country"),
                    r.title.endswith(")"),
                    _KIND_ORDER[r.kind],
                    -r.places,
                    r.title,
                )
            )

    def __len__(self) -> int:
        return len(self._by_title)

    def get(self, title: str) -> Region | None:
        return self._by_title.get(title)

    def resolve(self, name: str) -> str | None:
        """The title that a limit can use, or None when no article fits the name."""
        plain = normalize(name)
        for candidate in (plain, plain.removeprefix("the ")):
            if not candidate or candidate in NOT_A_LIMIT:
                continue
            title = ALIASES.get(candidate) or _GROUP_NAMES.get(candidate)
            if title and (title in GROUPS or title in self._by_title):
                return title
            if found := self._by_name.get(candidate):
                return found[0].title
        return None

    def closest(self, name: str) -> str | None:
        """How the one place is written that this misspelled name can mean. None when unsure.

        One wrong letter is allowed, and two from nine letters on, but never the first: people get
        that one right. Short names are close to too many others.
        """
        plain = normalize(name)
        if len(plain) < _SHORTEST_MISSPELLED:
            return None
        most = 1 if len(plain) < _TWO_MISTAKES else 2
        letters = set(plain)
        found: dict[int, list[str]] = defaultdict(list)
        for known in (*self._by_name, *_GROUP_NAMES):
            if known[:1] != plain[0] or abs(len(known) - len(plain)) > most:
                continue
            # Comparing two sets is cheap and rules nearly every name out.
            if len(letters ^ set(known)) <= 2 * most:
                distance = _mistakes(plain, known)
                if distance <= most:
                    found[distance].append(known)
        if not found:
            return None
        best = set(found[min(found)])
        title = self.resolve(best.pop()) if len(best) == 1 else None
        return re.sub(r"\s*\(.*\)$", "", title).rsplit("/", 1)[-1] if title else None

    def can_limit(self, title: str) -> bool:
        """Whether places are filed below this region. "The Sahel" has an article and is empty."""
        if title in GROUPS:
            return True
        region = self._by_title.get(title)
        return region is not None and (region.kind != "region" or region.places >= _HOLLOW)

    def mentions(self, text: str) -> list[Mention]:
        """The regions named in a question, without a model.

        Wide regions count wherever they stand. "Nice", "Reading", and "Orange" are towns, so a
        small place counts only after a word such as "in" or "not".
        """
        words = list(_WORD.finditer(text))
        found: list[Mention] = []
        at = 0
        while at < len(words):
            for length in range(min(_LONGEST_NAME, len(words) - at), 0, -1):
                start, end = words[at].start(), words[at + length - 1].end()
                mention = self._mention(text, start, end, found[-1] if found else None)
                if mention:
                    found.append(mention)
                    at += length
                    break
            else:
                at += 1
        return self._shared_words(text, found)

    def _shared_words(self, text: str, found: list[Mention]) -> list[Mention]:
        for match in _SHARED.finditer(text):
            title = self.resolve(f"{match[1]} {match[2]}") or self.resolve(
                f"{match[1]}ern {match[2]}"
            )
            if title and self.can_limit(title):
                role = _role(text[: match.start()], "")
                found.append(Mention(title, match.start(1), match.end(1), role))
        return sorted(found, key=lambda mention: mention.start)

    def _mention(self, text: str, start: int, end: int, last: Mention | None) -> Mention | None:
        written = text[start:end]
        plain = normalize(written)
        if plain in MONTHS_AND_SEASONS or (plain in CAPITALS_ONLY and not written.isupper()):
            return None
        title = self.resolve(plain)
        if title is None:
            return None
        before = text[:start]
        role = _role(before, text[end:])
        joined = last is not None and _JOINS.fullmatch(text[last.end : start]) is not None
        if joined and last is not None and role != "out":
            role = last.role
        if plain in ALSO_ADJECTIVES and role == "in" and not (joined or _INSIDE.search(before)):
            return None
        if self._is_wide(title, plain):
            return Mention(title, start, end, role)
        region = self._by_title.get(title)
        if region is None:
            return None
        named = written[0].isupper() or region.places > 0
        placed = joined or role != "in" or _INSIDE.search(before) is not None
        return Mention(title, start, end, role) if named and placed else None

    def _is_wide(self, title: str, plain: str) -> bool:
        if title in GROUPS or plain in ALIASES:
            return True
        region = self._by_title[title]
        if region.kind in ("continent", "country"):
            return True
        parent = self._by_title.get(region.parent or "")
        return (
            region.kind == "region"
            and region.places >= _WIDE
            and (parent is None or parent.kind in ("continent", "country"))
            and (len(plain.split()) > 1 or parent is None or parent.kind == "continent")
        )

    def is_inside(self, title: str, area: str) -> bool:
        """Whether `title` is filed somewhere below `area`, or below an article of that group."""
        areas = set(GROUPS.get(area, (area,)))
        region = self._by_title.get(title)
        steps = 0
        while region is not None and region.parent and steps < 30:
            if region.parent in areas:
                return True
            region = self._by_title.get(region.parent)
            steps += 1
        return title in areas and title != area

    def widen(self, title: str) -> str | None:
        """The region above a small place, for a search that found almost nothing inside."""
        region = self._by_title.get(title)
        if region is None or region.kind in ("continent", "country") or not region.parent:
            return None
        above = self._by_title.get(region.parent)
        return above.title if above and above.kind != "continent" else None


def _mistakes(one: str, other: str) -> int:
    """Letters to add, drop, change, or swap with their neighbour to get from one to the other."""
    before: list[int] = []
    row = list(range(len(other) + 1))
    for i, a in enumerate(one, 1):
        last, before, row = before, row, [i]
        for j, b in enumerate(other, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (a != b))
            if i > 1 and j > 1 and a == other[j - 2] and one[i - 2] == b:
                cost = min(cost, last[j - 2] + 1)
            row.append(cost)
    return row[-1]


def _role(before: str, after: str) -> Literal["in", "out", "origin"]:
    if _FROM.search(before):
        return "origin"
    if _PRICES.match(after):
        return "out"
    if _NOT.search(before):
        # "Somewhere like Bali" is praise, and "like Bali but cheaper" is not.
        if _LIKE.search(before) and not re.match(r"[^.?!]{0,3}\bbut\b", after):
            return "in"
        return "out"
    return "in"


_GROUP_NAMES = {normalize(title): title for title in GROUPS}


async def read_regions(connection: psycopg.AsyncConnection) -> Regions:
    cursor = await connection.execute("SELECT id, title, kind, parent_id FROM places")
    return Regions(await cursor.fetchall())


def expand(titles: Sequence[str]) -> list[str]:
    """The articles that stand for these titles, groups opened."""
    return list(dict.fromkeys(t for title in titles for t in GROUPS.get(title, (title,))))
