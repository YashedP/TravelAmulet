"""Turn an article's wikitext into plain text, one block per line, under its headings.

Templates decide most of the quality. The ones that carry facts (listings, markers, prices, climate
charts, region lists, warnings) are written out as sentences. Every other template is dropped,
because an unknown one is far more often decoration or maintenance than prose.
"""

import html
import re
import statistics
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

import mwparserfromhell
from mwparserfromhell.nodes import (
    Argument,
    Comment,
    ExternalLink,
    Heading,
    HTMLEntity,
    Node,
    Tag,
    Template,
    Text,
    Wikilink,
)
from mwparserfromhell.wikicode import Wikicode

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

LISTINGS = frozenset(
    {"see", "do", "buy", "eat", "drink", "sleep", "go", "listing", "learn", "vcard"}
)
EVENTS = frozenset({"event", "event-listing", "eventlisting"})
WARNINGS = {"warningbox": "Warning", "cautionbox": "Caution", "visarestriction": "Visa restriction"}
UNITS = {
    "km": "km", "kilometer": "km", "kilometre": "km", "mi": "mi", "mile": "mi", "m": "m",
    "meter": "m", "metre": "m", "ft": "ft", "foot": "ft", "feet": "ft", "yd": "yd", "yard": "yd",
    "in": "in", "inch": "in", "cm": "cm", "mm": "mm", "km2": "km²", "m2": "m²", "sqm": "m²",
    "mi2": "sq mi", "sqmi": "sq mi", "squaremile": "sq mi", "ft2": "sq ft", "sqft": "sq ft",
    "squarefeet": "sq ft", "squarefoot": "sq ft", "acre": "acres", "ha": "ha", "hectare": "ha",
    "kmh": "km/h", "km/h": "km/h", "mph": "mph", "kg": "kg", "g": "g", "lb": "lb", "oz": "oz",
    "l": "L", "ml": "ml", "c": "°C", "celsius": "°C", "f": "°F", "fahrenheit": "°F",
}  # fmt: skip
CURRENCY_SYMBOLS = {"EUR": "€", "GBP": "£", "JPY": "¥", "USD": "US$", "INR": "₹"}
# Three-letter templates that take a number and are not currencies.
NOT_CURRENCIES = frozenset({"ipa", "nrs", "bom"})
# Templates that only style or link their argument. The number is the argument to keep.
PASS_THROUGH = {
    "nowrap": 1, "center": 1, "ili": 1, "station": 1, "phone": 1, "email": 1, "iata": 1, "icao": 1,
    "faa lid": 1, "small": 1, "sub": 1, "big": 1, "lang": 2, "langd": 2, "legend": 2, "rint": 2,
    "rail-interchange": 2, "disclaimerbox": 1, "nycs": 1, "aur": 1, "nzr": 1, "rbe": 1,
    "routebox entry": 1,
}  # fmt: skip
CHARACTERS = {
    "!": "|",
    "'": "'",
    "okina": "ʻ",
    "snd": " – ",
    "spaced en dash": " – ",
    "emdash": "—",
}

DROPPED_TAGS = frozenset(
    {
        "ref", "references", "gallery", "mapframe", "maplink", "templatestyles", "imagemap",
        "timeline", "score", "hiero", "math", "style", "script", "section", "indicator",
        "noinclude", "includeonly",
    }
)  # fmt: skip
BLOCK_TAGS = frozenset({"div", "p", "blockquote", "center", "ul", "ol", "li", "dl", "dd", "dt"})
DROPPED_LINKS = frozenset({"file", "image", "category", "media"})
# [[de:Berlin]] is a sidebar link to another language, not text.
_LANGUAGE_LINK = re.compile(r"[a-z]{2,3}(-[a-z]+)?:")
_LINK_PREFIX = re.compile(r"^:?(?:[a-z]+:)+(?=\S)", re.IGNORECASE)

_QUOTES = re.compile(r"'{2,}")
_MAGIC_WORD = re.compile(r"__[A-Z]+__")
_SPACE = re.compile(r"[^\S\n]+")
_EMPTY_BRACKETS = re.compile(r"\(\s*[,;:/–-]*\s*\)|\[\s*\]")
_SPACE_BEFORE_MARK = re.compile(r" +([,;:.!?)](?:\s|$))", re.MULTILINE)
_REPEATED_COMMA = re.compile(r",(?: *,)+")
_LIST_MARK = re.compile(r"^[-*#:;\s]*(?=\S|$)")
_LEFTOVER = re.compile(
    r"\{\{[^{}\n]*\}\}|\[\[(?:File|Image):[^\]\n]*\]\]|\{\{|\}\}|\{\||\|\}|\[\[|\]\]"
)
_LEFTOVER_LINK = re.compile(r"\[\[(?:[^\[\]|\n]*\|)?([^\[\]\n]*)\]\]")
_BARE_ADDRESS = re.compile(r"\bhttps?://[^\s)\]]+")
# Rows of a table whose markup was too broken to parse.
_TABLE_REMAINS = re.compile(
    r"^[|!]\s*(?:[a-z]+=\S*\s*\|)?|\s*(?:\|\||!!)\s*(?:[a-z]+=\S*\s*\|)?", re.M
)
_TAG_REMAINS = re.compile(
    r"</?(?:br|small|big|span|div|sup|sub|center|ref|b|i|u|s|p|nowiki|font|gallery|li|ul|table|tr|td|th)\b[^<>\n]*>",
    re.IGNORECASE,
)


@dataclass(slots=True)
class Section:
    path: tuple[str, ...]
    lines: list[str]


@dataclass(slots=True)
class CleanArticle:
    sections: list[Section]
    latitude: float | None
    longitude: float | None


def clean(wikitext: str) -> CleanArticle:
    renderer = _Renderer()
    path: list[tuple[int, str]] = []
    sections: list[Section] = []
    pending: list[Node] = []

    def close_section() -> None:
        lines = tidy(renderer.render(pending))
        if lines:
            sections.append(Section(tuple(title for _, title in path), lines))
        pending.clear()

    for node in mwparserfromhell.parse(wikitext, skip_style_tags=True).nodes:
        if not isinstance(node, Heading):
            pending.append(node)
            continue
        close_section()
        title = " ".join(tidy(renderer.render(node.title.nodes)))
        while path and path[-1][0] >= node.level:
            path.pop()
        if title:
            path.append((node.level, title))
    close_section()

    latitude, longitude = renderer.coordinates()
    return CleanArticle(sections, latitude, longitude)


def tidy(text: str) -> list[str]:
    """Split rendered text into clean lines, with '- ' in front of list items."""
    text = _LEFTOVER.sub("", _LEFTOVER_LINK.sub(r"\1", html.unescape(text)))
    text = _BARE_ADDRESS.sub("", _TABLE_REMAINS.sub(" ", text))
    text = _MAGIC_WORD.sub("", _QUOTES.sub("", _TAG_REMAINS.sub(" ", text)))
    text = _SPACE.sub(" ", text)
    text = _SPACE_BEFORE_MARK.sub(r"\1", _EMPTY_BRACKETS.sub("", text))
    text = _REPEATED_COMMA.sub(",", text)
    lines = []
    for raw in text.split("\n"):
        mark = _LIST_MARK.match(raw)
        marks = mark[0] if mark else ""
        body = raw[len(marks) :].strip()
        if not any(character.isalnum() for character in body):
            continue
        # A sign belongs to its number: "-5°C" is not a list item.
        if marks.endswith("-") and body[0].isdigit():
            body = "-" + body
        lines.append(f"- {body}" if "*" in marks or "#" in marks else body)
    return lines


@dataclass(slots=True)
class _Renderer:
    geo: tuple[float, float] | None = None
    listing_points: list[tuple[float, float]] = field(default_factory=list)

    def coordinates(self) -> tuple[float | None, float | None]:
        """The article's own point, or the middle of its listings."""
        if self.geo:
            return self.geo
        if not self.listing_points:
            return None, None
        latitudes, longitudes = zip(*self.listing_points, strict=True)
        return statistics.median(latitudes), statistics.median(longitudes)

    def render(self, nodes: Iterable[Node]) -> str:
        return "".join(self._node(node) for node in nodes)

    def _node(self, node: Node) -> str:
        match node:
            case Text():
                return node.value
            case HTMLEntity():
                try:
                    return node.normalize()
                except (ValueError, OverflowError):
                    return ""
            case Template():
                return self._template(node)
            case Wikilink():
                return self._wikilink(node)
            case ExternalLink():
                # A bare address has no title and reads as noise.
                return self.render(node.title.nodes) if node.title and node.brackets else ""
            case Tag():
                return self._tag(node)
            case Heading():
                return f"\n{self.render(node.title.nodes)}\n"
            case Comment() | Argument():
                return ""
            case _:
                return ""

    def _wikilink(self, node: Wikilink) -> str:
        target = str(node.title).strip()
        prefix = target.split(":", 1)[0].strip().lower() if ":" in target else ""
        if prefix in DROPPED_LINKS:
            return ""
        if node.text is not None and (label := self.render(node.text.nodes).strip()):
            return label
        if _LANGUAGE_LINK.match(target):
            return ""
        name = _LINK_PREFIX.sub("", self.render(node.title.nodes)).lstrip(":").replace("_", " ")
        page, _, section = name.partition("#")
        return f"{page} ({section})" if page and section else page or section

    def _tag(self, node: Tag) -> str:
        name = str(node.tag).strip().lower()
        if node.wiki_markup and name in ("li", "dt", "dd"):
            return str(node.wiki_markup)
        if name in ("br", "hr"):
            return "\n"
        if name in DROPPED_TAGS or node.contents is None:
            return ""
        if name == "table":
            return self._table(node.contents)
        content = self.render(node.contents.nodes)
        return f"\n{content}\n" if name in BLOCK_TAGS else content

    def _table(self, contents: Wikicode) -> str:
        """Write each row as one line. A row under a header row names its columns."""
        header: list[str] = []
        lines = []
        for cells in _rows(contents):
            values = [self._line(cell.contents) for cell in cells]
            if not any(values):
                continue
            if len(values) == 1 and values[0].startswith("+"):
                lines.append(values[0].lstrip("+ "))  # the table's caption
            elif not header and len(cells) > 1 and all(str(cell.tag) == "th" for cell in cells):
                header = values
            elif header and len(values) == len(header):
                pairs = zip(header, values, strict=True)
                lines.append("; ".join(f"{h}: {v}" if h else v for h, v in pairs if v))
            else:
                lines.append("; ".join(value for value in values if value))
        # A header with no rows under it is a layout trick, and its text still counts.
        if header and not lines:
            lines.append("; ".join(value for value in header if value))
        return "\n" + "".join(f"* {line}\n" for line in lines)

    def _template(self, node: Template) -> str:
        name = str(node.name).strip().lower().replace("_", " ").removeprefix("template:")
        if name in CHARACTERS:
            return CHARACTERS[name]
        if name in LISTINGS or name in EVENTS:
            return self._listing(node, is_event=name in EVENTS)
        if name in WARNINGS:
            return f"\n{WARNINGS[name]}: {self._line(_argument(node, 1))}\n"
        if name in PASS_THROUGH:
            return self._line(_argument(node, PASS_THROUGH[name]))
        if name in UNITS:
            value = self._line(_argument(node, 1))
            space = "" if UNITS[name].startswith("°") else " "
            return f"{value}{space}{UNITS[name]}" if value else ""
        if handler := _HANDLERS.get(name):
            return handler(self, node)
        if re.fullmatch(r"[a-z]{3}", name) and name not in NOT_CURRENCIES:
            return self._money(name.upper(), self._line(_argument(node, 1)))
        return ""

    def _line(self, value: Wikicode | None) -> str:
        """Render a value that has to stay on one line."""
        if value is None:
            return ""
        return " ".join(line.removeprefix("- ") for line in tidy(self.render(value.nodes)))

    def _money(self, code: str, amount: str) -> str:
        if not any(character.isdigit() for character in amount):
            return ""
        return CURRENCY_SYMBOLS.get(code, f"{code} ") + amount

    def _listing(self, node: Template, *, is_event: bool) -> str:
        def value(name: str) -> str:
            return self._line(_argument(node, name))

        self._note_point(node)
        name, alternative = value("name"), value("alt")
        title = f"{name} ({alternative})" if name and alternative else name or alternative
        address, directions = value("address"), value("directions")
        if directions:
            address = f"{address} ({directions})" if address else directions
        if is_event:
            address = ", ".join(filter(None, (value("location"), value("country"), address)))
            starts = _date(value("date"), value("month"), value("year"))
            ends = _date(value("enddate"), value("endmonth"), value("endyear"))
            dates = " to ".join(filter(None, (starts, ends)))
        else:
            dates = ""

        sentences = [
            ", ".join(filter(None, (title, address))),
            dates,
            value("content") or value("description"),
            _labelled("Hours", value("hours")),
            _labelled("Check-in", value("checkin")),
            _labelled("Check-out", value("checkout")),
            _labelled("Price", value("price")),
        ]
        text = " ".join(_sentence(sentence) for sentence in sentences if sentence)
        return f"\n* {text}\n" if text else ""

    def _note_point(self, node: Template) -> None:
        point = _point(_argument(node, "lat"), _argument(node, "long"))
        if point:
            self.listing_points.append(point)

    def _marker(self, node: Template) -> str:
        self._note_point(node)
        return self._line(_argument(node, "name"))

    def _map_item(self, node: Template) -> str:
        return " ".join(
            filter(None, (self._line(_argument(node, key)) for key in ("name", "content")))
        )

    def _geo(self, node: Template) -> str:
        self.geo = self.geo or _point(_argument(node, 1), _argument(node, 2))
        return ""

    def _convert(self, node: Template) -> str:
        """Keep the value and unit the author wrote: {{convert|5|-|6|km|mi}} is "5-6 km"."""
        values = [self._line(p.value) or str(p.value).strip() for p in _positional(node)]
        for index, value in enumerate(values):
            if index and not re.search(r"\d", value) and value not in _RANGE_WORDS:
                number = " ".join(values[:index]).replace(" - ", "-").replace(" – ", "–")
                return f"{number} {UNITS.get(value.lower(), value)}"
        return " ".join(values)

    def _road(self, node: Template) -> str:
        """{{European road|UK|M|4}} is a road sign that reads "M4"."""
        return "".join(self._line(p.value) for p in _positional(node)[1:])

    def _columns(self, node: Template) -> str:
        """Render every column of a template that only lays out a long list."""
        columns = filter(None, (_argument(node, key) for key in ("1", "left", "right")))
        return "\n" + "\n".join(self.render(column.nodes) for column in columns) + "\n"

    def _time(self, node: Template) -> str:
        return "–".join(filter(None, (self._line(_argument(node, n)) for n in (1, 2))))

    def _fraction(self, node: Template) -> str:
        parts = [self._line(p.value) for p in _positional(node)][:3]
        if len(parts) == 1:
            return f"1/{parts[0]}"
        return " ".join([*parts[:-2], "/".join(parts[-2:])])

    def _quote(self, node: Template) -> str:
        text = self._line(_argument(node, "text") or _argument(node, 1))
        author = self._line(_argument(node, "author") or _argument(node, 2))
        return f"\n{text}{f' ({author})' if author else ''}\n"

    def _infobox(self, node: Template) -> str:
        title = self._line(_argument(node, 1))
        body = self.render(content.nodes) if (content := _argument(node, 2)) else ""
        return f"\n{_sentence(title) if title else ''}\n{body}\n"

    def _anchor(self, node: Template) -> str:
        return self._line(_argument(node, "text"))

    def _unesco(self, node: Template) -> str:
        return self._line(_argument(node, 1)) or "UNESCO World Heritage Site"

    def _route_section(self, node: Template) -> str:
        parts = [self._line(_argument(node, key)) for key in ("name", "length", "duration")]
        return "\n" + ", ".join(filter(None, parts)) + "\n"

    def _region_list(self, node: Template) -> str:
        lines = []
        for number in range(1, 60):
            name = self._line(_argument(node, f"region{number}name"))
            if not name:
                continue
            items = self._line(_argument(node, f"region{number}items"))
            description = self._line(_argument(node, f"region{number}description"))
            head = f"{name} ({items})" if items else name
            lines.append(f"* {head}{f': {description}' if description else ''}")
        return "\n" + "\n".join(lines) + "\n"

    def _price_range(self, node: Template) -> str:
        labels = zip(("Budget", "Mid-range", "Splurge"), (1, 2, 3), strict=True)
        values = [(label, self._line(_argument(node, n))) for label, n in labels]
        text = "; ".join(f"{label}: {value}" for label, value in values if value)
        return f"\nPrice ranges. {text}\n" if text else ""

    def _climate(self, node: Template) -> str:
        """The chart takes twelve triples: low, high, and rain or snow, after the place's name."""
        values = [self._line(p.value) for p in _positional(node)]
        title, numbers = (values[0], values[1:37]) if values else ("", [])
        if len(numbers) < 36 or not all(re.search(r"\d", number) for number in numbers):
            return ""
        imperial = self._line(_argument(node, "units")).lower() == "imperial"
        degree, depth = ("°F", "in") if imperial else ("°C", "mm")
        months = [
            f"{month} {low} to {high}{degree}, {rain} {depth}"
            for month, low, high, rain in zip(
                MONTHS, numbers[0::3], numbers[1::3], numbers[2::3], strict=True
            )
        ]
        return self._climate_line(title, months)

    def _monthly_climate(self, node: Template) -> str:
        """The table names each value instead: janlow, janhigh, janprecip."""

        def value(month: str, key: str) -> str:
            return self._line(_argument(node, month.lower() + key))

        imperial = self._line(_argument(node, "units")).lower() == "imperial"
        degree, depth = ("°F", "in") if imperial else ("°C", "mm")
        months = []
        for month in MONTHS:
            low, high, rain = value(month, "low"), value(month, "high"), value(month, "precip")
            if not low or not high:
                return ""
            months.append(f"{month} {low} to {high}{degree}{f', {rain} {depth}' if rain else ''}")
        return self._climate_line(self._line(_argument(node, "title")), months)

    @staticmethod
    def _climate_line(title: str, months: list[str]) -> str:
        place = f" in {title}" if title else ""
        measures = "average low to high, rain and snow"
        return f"\nClimate{place} by month ({measures}): {'; '.join(months)}.\n"


_RANGE_WORDS = frozenset({"-", "–", "—", "to", "and", "or", "x", "by", "+", "+/-", "±", "to(-)"})

_HANDLERS: dict[str, Callable[[_Renderer, Template], str]] = {
    "anchor": _Renderer._anchor,
    "climate chart": _Renderer._climate,
    "climate": _Renderer._monthly_climate,
    "convert": _Renderer._convert,
    "coordinates": _Renderer._geo,
    "currency": lambda r, n: r._money(r._line(_argument(n, 1)), r._line(_argument(n, 2))),
    "cvt": _Renderer._convert,
    "embassy": _Renderer._columns,
    "eatpricerange": _Renderer._price_range,
    "european road": _Renderer._road,
    "frac": _Renderer._fraction,
    "geo": _Renderer._geo,
    "infobox": _Renderer._infobox,
    "mapgroup-item": _Renderer._map_item,
    "marker": _Renderer._marker,
    "plainlist": _Renderer._columns,
    "quote": _Renderer._quote,
    "regionlist": _Renderer._region_list,
    "routesection": _Renderer._route_section,
    "sleeppricerange": _Renderer._price_range,
    "time": _Renderer._time,
    "unesco": _Renderer._unesco,
    "unesco world heritage site": _Renderer._unesco,
    "units": _Renderer._convert,
}


def _rows(table: Wikicode) -> Iterator[list[Tag]]:
    # Cells of the first row may stand in the table itself, without a "|-" above them. So does
    # the caption, which the parser takes for a cell that starts with "+".
    loose: list[Tag] = []
    for node in table.nodes:
        if not isinstance(node, Tag):
            continue
        if str(node.tag) in ("td", "th"):
            if str(node.contents).startswith("+"):
                yield [node]
            else:
                loose.append(node)
        elif str(node.tag) == "tr":
            if loose:
                yield loose
                loose = []
            yield _cells(node)
    if loose:
        yield loose


def _cells(row: Tag) -> list[Tag]:
    if row.contents is None:
        return []
    return [
        node
        for node in row.contents.nodes
        if isinstance(node, Tag) and str(node.tag) in ("td", "th")
    ]


def _argument(node: Template, name: str | int) -> Wikicode | None:
    # Template.get() compares every name again; the last value wins, as in MediaWiki.
    wanted = str(name)
    for parameter in reversed(node.params):
        if parameter.name.strip().lower() == wanted:
            return parameter.value
    return None


def _positional(node: Template) -> list:
    return [parameter for parameter in node.params if not parameter.showkey]


def _point(latitude: Wikicode | None, longitude: Wikicode | None) -> tuple[float, float] | None:
    try:
        point = float(str(latitude).strip()), float(str(longitude).strip())
    except ValueError:
        return None
    # An editor's 0,0 means "unknown". The comparisons also refuse NaN.
    on_earth = abs(point[0]) <= 90 and abs(point[1]) <= 180
    return point if on_earth and point != (0, 0) else None


def _date(day: str, month: str, year: str) -> str:
    return " ".join(filter(None, (day, month, year)))


def _labelled(label: str, value: str) -> str:
    return f"{label}: {value}" if value else ""


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?", "…", '."', ".)", ":")) else f"{text}."
