"""Read the US State Department's travel advisories: https://cadataapi.state.gov

The feed is a JSON list. Its country codes are unusable (Gaza and the West Bank carry Israel's,
several islands share one), so an entry is matched by the name in its title.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from typing import Any

LABELS = {
    1: "Exercise Normal Precautions",
    2: "Exercise Increased Caution",
    3: "Reconsider Travel",
    4: "Do Not Travel",
}

# Names in the feed, as normalize_name() spells them, and the Wikivoyage articles they are about.
# Every other name is the same on both sides.
WIKIVOYAGE_TITLES = {
    "burma": ("Myanmar",),
    "cabo verde": ("Cape Verde",),
    "czechia": ("Czech Republic",),
    "french saint martin": ("Saint Martin",),
    "gaza": ("Gaza Strip",),
    "georgia": ("Georgia (country)",),
    "kyrgyz republic": ("Kyrgyzstan",),
    "naoero": ("Nauru",),
    "republic of congo": ("Republic of the Congo",),
    "saba and sint eustatius": ("Saba", "Sint Eustatius"),
    "sint maarten": ("Saint Martin",),
}
# Articles that places.country never names, but that have an advisory of their own.
OTHER_AREAS = ("Antarctica", "Gaza Strip", "West Bank")
# An old entry about four islands that all have newer entries of their own.
SUPERSEDED = frozenset({"french west indies"})

LINK_PREFIX = "https://travel.state.gov/"
MAX_REASON_LENGTH = 200

_TITLE = re.compile(
    r"(?P<name>.+?)(?:\s+Travel Advisory)?\s*[-\u2013\u2014]\s*Level\s*(?P<level>[1-4])\b"
)
# To the end of the sentence. The period in "U.S. citizens" does not end one.
_REASON = re.compile(r"\bdue to (?:the )?(?:risks? of )?(?P<reason>.+?)(?:(?<!U\.S)\.(?=\s|$)|$)")


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    level: int
    reason: str | None
    summary: str
    url: str
    issued_at: datetime

    @property
    def has_own_page(self) -> bool:
        return "/destination." in self.url


@dataclass(slots=True)
class Matched:
    """What a feed says about our countries, and what was left over on each side."""

    by_country: dict[str, Entry] = field(default_factory=dict)
    unknown_names: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


def read_entries(feed: Any) -> tuple[list[Entry], list[str]]:
    """Return the entries and the titles of those that could not be read."""
    if not isinstance(feed, list):
        raise ValueError("the feed is not a list")
    entries, unreadable = [], []
    for item in feed:
        try:
            entries.append(_read(item))
        except (AttributeError, KeyError, TypeError, ValueError):
            title = item.get("Title") if isinstance(item, dict) else None
            unreadable.append(str(title)[:100])
    return entries, unreadable


def _read(item: Mapping[str, Any]) -> Entry:
    title = _TITLE.match(" ".join(item["Title"].split()))
    if title is None:
        raise ValueError("no level in the title")
    if not item["Link"].startswith(LINK_PREFIX):
        raise ValueError("the link leads to another site")
    issued_at = datetime.fromisoformat(item["Published"])
    if issued_at.tzinfo is None:
        raise ValueError("the date has no zone")
    level = int(title["level"])
    summary = plain_text(item["Summary"])
    return Entry(
        name=title["name"],
        level=level,
        reason=read_reason(summary) if level > 1 else None,
        summary=summary,
        url=item["Link"],
        issued_at=issued_at,
    )


def match(entries: Iterable[Entry], countries: Iterable[str]) -> Matched:
    """Map entries to the titles that `places` uses. An entry whose name is new stays unmatched
    and is reported: a wrong guess would put a warning on the wrong country."""
    titles = {normalize_name(title): title for title in (*countries, *OTHER_AREAS)}
    known = set(titles.values())
    result = Matched()
    chosen: dict[str, Entry] = {}
    for entry in entries:
        name = normalize_name(entry.name)
        if name in SUPERSEDED:
            continue
        aliases = WIKIVOYAGE_TITLES.get(name)
        found = [t for t in aliases if t in known] if aliases else [titles.get(name)]
        if not found or found == [None]:
            result.unknown_names.append(entry.name)
            continue
        for country in found:
            other = chosen.get(country)
            if other is None or _replaces(entry, other):
                chosen[country] = entry
    result.by_country = chosen
    return result


def _replaces(new: Entry, old: Entry) -> bool:
    if normalize_name(new.name) == normalize_name(old.name):
        # The same country twice: the feed keeps some old pages.
        return (new.issued_at, new.has_own_page) > (old.issued_at, old.has_own_page)
    # Two parts of one article, such as the two sides of Saint Martin: the stricter one.
    return new.level > old.level


def normalize_name(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name.replace("\u2019", "'"))
    plain = "".join(c for c in plain if not unicodedata.combining(c)).lower()
    plain = " ".join(plain.replace("&", " and ").replace("-", " ").replace(",", " ").split())
    return plain.removeprefix("the ")


def read_reason(summary: str) -> str | None:
    """Take "crime and terrorism" from "Exercise increased caution in X due to crime and terrorism."

    Only the first line counts. Later ones are about parts of the country.
    """
    found = _REASON.search(summary.split("\n", 1)[0])
    if found is None or len(found["reason"]) > MAX_REASON_LENGTH:
        return None
    return found["reason"].strip()


class _Text(HTMLParser):
    """Turn the summary's HTML into lines. Links keep their label and lose their address, some of
    which point into the department's own network."""

    BLOCKS = frozenset({"p", "br", "li", "ul", "ol", "div", "h1", "h2", "h3", "h4", "h5", "h6"})
    HIDDEN = frozenset({"script", "style"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines = [""]
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: ARG002
        if tag in self.HIDDEN:
            self._hidden += 1
        elif tag in self.BLOCKS:
            self.lines.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HIDDEN:
            self._hidden = max(self._hidden - 1, 0)
        elif tag in self.BLOCKS:
            self.lines.append("")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.lines[-1] += data


def plain_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    visible = ("".join(c for c in line if unicodedata.category(c) != "Cf") for line in parser.lines)
    lines = [line for raw in visible if (line := " ".join(raw.split()))]
    # A few entries repeat their heading as the start of the first sentence.
    if len(lines) > 1 and lines[1].startswith(lines[0]):
        del lines[0]
    # Most entries begin "Reconsider travel<p>to Oman due to ...": one sentence in two blocks.
    if len(lines) > 1 and lines[1][0].islower():
        lines[:2] = [f"{lines[0]} {lines[1]}"]
    return "\n".join(lines)
