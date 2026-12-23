"""Turn Wikivoyage wikitext into plain text, split by section.

Quotes in questions.jsonl are copied from this plain text, so the validator and
the labelling tool must share this file. Standard library only.
"""

import html
import re

LISTINGS = {"see", "do", "buy", "eat", "drink", "sleep", "listing", "go", "marker", "event"}
BOXES = {"cautionbox", "warningbox", "infobox", "disclaimerbox"}
UNITS = {
    "km", "mi", "m", "ft", "ha", "acre", "km2", "sqmi", "kg", "lb", "l", "gal", "c", "f",
}  # fmt: skip
LANGUAGE = {"lang", "nowrap", "abbr", "small"}
CURRENCY_SYMBOLS = {"usd": "$", "eur": "€", "gbp": "£"}

COMMENT = re.compile(r"<!--.*?-->", re.S)
REFERENCE = re.compile(r"<ref[^>/]*/>|<ref[^>]*>.*?</ref>", re.S | re.I)
DROPPED_TAGS = re.compile(r"<(gallery|math|maplink|mapframe)\b[^>]*>.*?</\1>", re.S | re.I)
TAG = re.compile(r"</?[a-zA-Z][^<>]*>")
TEMPLATE = re.compile(r"\{\{([^{}]*)\}\}")
LINK = re.compile(r"\[\[([^\[\]]*)\]\]")
EXTERNAL_LINK = re.compile(r"\[(?:https?:)?//[^\s\]]+\s*([^\]]*)\]")
BARE_URL = re.compile(r"https?://\S+")
HEADING = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$")
SPACE = re.compile(r"\s+")


def _arguments(body: str) -> tuple[str, list[str], dict[str, str]]:
    name, *parts = body.split("|")
    positional: list[str] = []
    named: dict[str, str] = {}
    for part in parts:
        key, separator, value = part.partition("=")
        if separator and re.fullmatch(r"\s*[\w -]{1,20}\s*", key):
            named[key.strip().lower()] = value.strip()
        else:
            positional.append(part.strip())
    return name.strip().lower(), positional, named


def _render_template(match: re.Match[str]) -> str:
    name, positional, named = _arguments(match.group(1))
    if name in LISTINGS:
        fields = [named.get("name", ""), named.get("content", ""), named.get("price", "")]
        return ". ".join(field.rstrip(". ") for field in fields if field) + (
            "." if any(fields) and name != "marker" else ""
        )
    if name in BOXES:
        return "\n" + " ".join(positional[:1] or [named.get("1", "")]) + "\n"
    if name in UNITS and positional:
        return f"{positional[0]} {name}"
    if name in LANGUAGE and positional:
        return positional[-1]
    if re.fullmatch(r"[a-z]{3}", name) and positional and re.match(r"[\d.,]", positional[0]):
        return CURRENCY_SYMBOLS.get(name, f"{name.upper()} ") + positional[0]
    return ""


def _render_link(match: re.Match[str]) -> str:
    target, *rest = match.group(1).split("|")
    if re.match(r"\s*(file|image|category)\s*:", target, re.I):
        return ""
    return rest[-1] if rest else target.lstrip(":")


def _repeat(pattern: re.Pattern[str], render, text: str) -> str:
    for _ in range(12):
        text, count = pattern.subn(render, text)
        if not count:
            break
    return text


def to_plain(wikitext: str) -> str:
    """Remove markup. Headings keep their `==` marks so sections can be split."""
    text = COMMENT.sub("", wikitext)
    text = REFERENCE.sub("", text)
    text = DROPPED_TAGS.sub("", text)
    # Links first: a pipe inside a link must not split a template's arguments.
    text = _repeat(LINK, _render_link, text)
    text = _repeat(TEMPLATE, _render_template, text)
    text = EXTERNAL_LINK.sub(r"\1", text)
    text = BARE_URL.sub("", text)
    text = TAG.sub("", text)
    text = re.sub(r"'{2,5}", "", text)
    text = html.unescape(text)
    lines = []
    for line in text.splitlines():
        if re.match(r"\s*(\{\||\|\}|\|-)", line):
            continue
        lines.append(re.sub(r"^\s*(?:[|!*#:;]\s*)+", "", line))
    return "\n".join(lines)


def normalise(text: str) -> str:
    return SPACE.sub(" ", text).strip()


def split_sections(wikitext: str) -> list[tuple[str, str]]:
    """Return (section path, plain text) pairs. The text above the first heading is `Lead`."""
    stack: list[tuple[int, str]] = []
    sections: list[tuple[str, list[str]]] = [("Lead", [])]
    for line in to_plain(wikitext).splitlines():
        heading = HEADING.match(line)
        if heading is None:
            sections[-1][1].append(line)
            continue
        level = len(heading.group(1))
        stack = [entry for entry in stack if entry[0] < level]
        stack.append((level, normalise(heading.group(2))))
        sections.append((" > ".join(name for _, name in stack), []))
    joined = ((path, "\n".join(lines).strip()) for path, lines in sections)
    return [(path, text) for path, text in joined if text]


def parent_of(wikitext: str) -> str | None:
    """The article this place sits under, from {{IsPartOf|...}}."""
    match = re.search(r"\{\{\s*is ?part ?of\s*\|\s*([^{}|]+)", wikitext, re.I)
    return normalise(match.group(1).replace("_", " ")) if match else None
