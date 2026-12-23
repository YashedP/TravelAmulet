"""Split a clean article into passages of roughly 200 to 300 words."""

import math
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby

from travelamulet_ai.wikivoyage.clean import Section

MAX_WORDS = 300
# A section is divided evenly, so its last passage is not a scrap.
AIM_WORDS = 260
OVERLAP_WORDS = 40
# Neighbouring subsections shorter than this share a passage.
SHORT_WORDS = 150
# BERT models such as bge read 512 tokens and silently ignore the rest.
MAX_TOKENS = 512

# Links to other pages, not text about this one.
LEFT_OUT = frozenset({"see also", "external links"})

SEPARATOR = " > "
_SENTENCE_END = re.compile(r"(?<=[.!?…。])\s+")

TokenCounter = Callable[[list[str]], list[int]]


@dataclass(frozen=True, slots=True)
class Passage:
    section_path: str
    text: str
    token_count: int


@dataclass(frozen=True, slots=True)
class _Unit:
    """A line, or a part of a line too long to stay whole."""

    text: str
    words: int
    tokens: int
    starts_line: bool = True


def embedding_text(breadcrumb: str, section_path: str, text: str) -> str:
    """What the model reads: a passage alone rarely says which place it is about."""
    return "\n".join(filter(None, (breadcrumb, section_path, text)))


def split(
    sections: Sequence[Section], breadcrumb: str, count_tokens: TokenCounter
) -> list[Passage]:
    passages = []
    sections = [s for s in sections if not (s.path and s.path[0].lower() in LEFT_OUT)]
    # No passage crosses a top-level heading. The lead has an empty path.
    for _, group in groupby(sections, key=lambda section: section.path[:1]):
        for path, lines in _merge_short(list(group)):
            section_path = SEPARATOR.join(path)
            prefix = count_tokens([embedding_text(breadcrumb, section_path, "")])[0]
            # Two tokens mark the start and end. Counting line by line can differ by a few.
            room = MAX_TOKENS - prefix - 8
            units = [
                part
                for unit in _measure(lines, count_tokens)
                for part in _fit(unit, room, count_tokens)
            ]
            texts = [_join(chunk) for chunk in _pack(units, room, count_tokens)]
            counts = count_tokens([embedding_text(breadcrumb, section_path, t) for t in texts])
            passages += [
                Passage(section_path, text, tokens + 2)
                for text, tokens in zip(texts, counts, strict=True)
            ]
    return passages


def _merge_short(sections: list[Section]) -> Iterator[tuple[tuple[str, ...], list[str]]]:
    """Join runs of short neighbours under their common heading, keeping their own as a line."""
    run: list[Section] = []
    run_words = 0
    for section in sections:
        words = _words(section.lines)
        if run and (words >= SHORT_WORDS or run_words + words > MAX_WORDS):
            yield _joined(run)
            run, run_words = [], 0
        run.append(section)
        run_words += words
        if words >= SHORT_WORDS:
            yield _joined(run)
            run, run_words = [], 0
    if run:
        yield _joined(run)


def _joined(run: list[Section]) -> tuple[tuple[str, ...], list[str]]:
    if len(run) == 1:
        return run[0].path, run[0].lines
    common = run[0].path
    for section in run[1:]:
        shared = 0
        for ours, theirs in zip(common, section.path, strict=False):
            if ours != theirs:
                break
            shared += 1
        common = common[:shared]
    lines = []
    for section in run:
        if heading := SEPARATOR.join(section.path[len(common) :]):
            lines.append(f"{heading}:")
        lines += section.lines
    return common, lines


def _pack(units: list[_Unit], room: int, count_tokens: TokenCounter) -> Iterator[list[_Unit]]:
    def fits(chunk: list[_Unit], unit: _Unit) -> bool:
        words = sum(u.words for u in chunk) + unit.words
        return words <= MAX_WORDS and sum(u.tokens for u in chunk) + unit.tokens <= room

    def aim_for(words: int) -> float:
        return words / -(-words // AIM_WORDS) if words > MAX_WORDS else math.inf

    left = sum(unit.words for unit in units)
    aim = aim_for(left)
    # A chunk may open with words the one before it already has.
    opening: list[_Unit] = []
    fresh: list[_Unit] = []
    for unit in units:
        # Stop at whichever edge of this unit lies nearer to the aim.
        enough = sum(u.words for u in fresh) + unit.words / 2 > aim
        if fresh and (enough or not fits(opening + fresh, unit)):
            # A heading, or the start of a list, goes with what it introduces.
            if len(fresh) > 1 and fresh[-1].text.endswith(":") and fits(fresh[-1:], unit):
                yield opening + fresh[:-1]
                opening, fresh = [], fresh[-1:]
            else:
                yield opening + fresh
                overlap = _overlap(fresh, count_tokens)
                opening, fresh = overlap if fits(overlap, unit) else [], []
            aim = aim_for(left + sum(u.words for u in fresh))
        fresh.append(unit)
        left -= unit.words
    if fresh:
        yield opening + fresh


def _overlap(chunk: list[_Unit], count_tokens: TokenCounter) -> list[_Unit]:
    """The end of a paragraph, to open the next passage with. A list item stands on its own."""
    start = max((n for n, unit in enumerate(chunk) if unit.starts_line), default=0)
    line = _join(chunk[start:])
    if line.startswith("- "):
        return []
    sentences = _SENTENCE_END.split(line)
    kept: list[str] = []
    while sentences and _words([sentences[-1], *kept]) <= OVERLAP_WORDS:
        kept.insert(0, sentences.pop())
    overlap = _measure([" ".join(kept)], count_tokens)
    # In a script without spaces, a "word" can be a whole paragraph.
    return [unit for unit in overlap if unit.tokens <= 2 * OVERLAP_WORDS]


def _fit(unit: _Unit, room: int, count_tokens: TokenCounter) -> Iterator[_Unit]:
    """Cut a unit that fills a passage alone: by sentence, then by word, then by character."""
    limit = min(room, MAX_TOKENS // 2)
    if unit.words <= AIM_WORDS // 2 and unit.tokens <= limit:
        yield unit
        return
    first = True
    for piece in _measure(_SENTENCE_END.split(unit.text), count_tokens):
        for part in _halve(piece, limit, count_tokens):
            yield _Unit(part.text, part.words, part.tokens, starts_line=first and unit.starts_line)
            first = False


def _halve(unit: _Unit, limit: int, count_tokens: TokenCounter) -> Iterator[_Unit]:
    if unit.words <= AIM_WORDS // 2 and unit.tokens <= limit:
        yield unit
        return
    middle = len(unit.text) // 2
    # Chinese and Thai have no spaces to cut at.
    space = unit.text.find(" ", middle)
    cut = space if 0 < space < len(unit.text) - 1 else middle
    for half in _measure([unit.text[:cut].strip(), unit.text[cut:].strip()], count_tokens):
        yield from _halve(half, limit, count_tokens)


def _measure(texts: Iterable[str], count_tokens: TokenCounter) -> list[_Unit]:
    texts = [text for text in texts if text]
    counts = count_tokens(texts) if texts else []
    return [_Unit(t, _words([t]), n) for t, n in zip(texts, counts, strict=True)]


def _join(units: list[_Unit]) -> str:
    text = units[0].text
    for unit in units[1:]:
        text += ("\n" if unit.starts_line else " ") + unit.text
    return text


def _words(lines: Iterable[str]) -> int:
    return sum(len(line.split()) for line in lines)
