"""Checks what a model wrote against the passage it names. No model takes part in this.

A claim is kept when its quote stands in the passage and the claim says nothing that the quote,
the place's name, or the section does not: no other number, no other name, no address.
"""

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from travelamulet_ai.regions import normalize

MIN_QUOTE_WORDS = 3
MAX_QUOTE_WORDS = 60
MAX_CLAIM = 240
# For a quote with words missing: this many words in a row, and this share of it, have to stand.
MIN_STRETCH = 6
MIN_STRETCH_SHARE = 0.6
# The share of a claim's content words that has to be in the quote, the name, or the heading.
MIN_SUPPORT = 0.3

type Problem = Literal[
    "unknown_place",
    "unknown_need",
    "unknown_passage",  # The passage was not given to the model, or belongs to another place.
    "quote_not_found",
    "quote_too_short",
    "number_not_in_quote",
    "name_not_in_quote",
    "address",  # A link, a mail address, or a phone number.
    "not_about_quote",
    "empty",
    "repeated",
]


@dataclass(frozen=True, slots=True)
class Quote:
    """`text[start:end] == quote`, counted in code points."""

    start: int
    end: int
    quote: str


_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_SAME = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def _tokens(text: str) -> list[tuple[str, int, int]]:
    """Words without case, accents, or punctuation, each with its place in the text."""
    found = []
    for match in _TOKEN.finditer(text):
        plain = unicodedata.normalize("NFKD", match[0].casefold())
        plain = "".join(c for c in plain if not unicodedata.combining(c))
        found.append((plain, match.start(), match.end()))
    return found


def find_quote(quote: str, text: str) -> Quote | None:
    """Where the quote stands in the passage.

    Models change quotation marks, dashes, spaces, and capitals when they copy. Words and their
    order have to be the same: a paraphrase is not a quote. A quote with "..." in it counts by
    its longest part. When a model left words out, the longest stretch that does stand there is
    the quote, if it is most of what was asked for. The claim is then held against that stretch.
    """
    parts = re.split(r"\.{3,}|…", quote)
    wanted = [word for word, _, _ in _tokens(max(parts, key=len))]
    if not wanted:
        return None
    there = _tokens(text)
    words = [word for word, _, _ in there]
    size = len(wanted)
    for at in range(len(words) - size + 1):
        if words[at : at + size] == wanted:
            start, end = there[at][1], there[at + size - 1][2]
            start, end = _with_signs(text, start, end)
            return Quote(start, end, text[start:end])
    match = SequenceMatcher(None, words, wanted, autojunk=False).find_longest_match()
    if match.size >= max(MIN_STRETCH, size * MIN_STRETCH_SHARE):
        start, end = there[match.a][1], there[match.a + match.size - 1][2]
        start, end = _with_signs(text, start, end)
        return Quote(start, end, text[start:end])
    return None


def _with_signs(text: str, start: int, end: int) -> tuple[int, int]:
    """Keep the signs that belong to the words: "$25", "20%", "(solo)"."""
    while start > 0 and text[start - 1] in "$€£¥+~":
        start -= 1
    while end < len(text) and text[end] in "%°€£$":
        end += 1
    return start, end


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_NUMBER_WORDS = {
    **{"two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7"},
    **{"eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12"},
    **{"hundred": "100", "thousand": "1000", "million": "1000000", "dozen": "12"},
}
_ADDRESS = re.compile(
    r"https?:|www\.|\S@\S|\b[\w-]+\.(?:com|net|org|io|co|info|biz|travel|shop|xyz|me|ru|link|site"
    r"|online|app|dev)\b|[+(]?\d[\d\s().-]{7,}\d|[<>\[\]{}|`]|javascript|\bdot com\b",
    re.IGNORECASE,
)
_STOPWORDS = frozenset(
    (
        *("a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "can", "do", "for"),
        *("from", "has", "have", "here", "if", "in", "into", "is", "it", "its", "like", "many"),
        *("may", "more", "most", "no", "not", "of", "on", "one", "or", "other", "over", "some"),
        *("such", "than", "that", "the", "their", "them", "there", "these", "they", "this"),
        *("to", "up", "very", "was", "well", "were", "what", "when", "where", "which", "while"),
        *("who", "will", "with", "you", "your", "all", "also", "any", "about", "so", "s", "t"),
        *("place", "places", "offers", "offer", "available", "including", "includes", "guide"),
        *("during", "located", "location"),
        *("visitors", "travellers", "travelers", "people", "area", "town", "city", "region"),
    )
)
_NEGATION = re.compile(
    r"\b(?:not|no|never|none|without|cannot|\w+n['’]t|avoid|closed|dangerous|unsafe|illegal"
    r"|prohibited|forbidden|hardly|rarely|few|little|lack\w*)\b",
    re.IGNORECASE,
)


def _numbers(text: str) -> set[str]:
    found = {re.sub(r"[.,](?=\d{3}\b)", "", n).replace(",", ".") for n in _NUMBER.findall(text)}
    words = {_NUMBER_WORDS[w] for w, _, _ in _tokens(text) if w in _NUMBER_WORDS}
    return found | words


def _stems(text: str) -> set[str]:
    return {
        word[:5]
        for word, _, _ in _tokens(text)
        if word not in _STOPWORDS and len(word) > 2 and not word.isdigit()
    }


def _names(claim: str) -> set[str]:
    """Words with a capital inside a sentence: places, people, companies."""
    found = set()
    for match in re.finditer(r"[^\W\d_][\w'’-]*", claim):
        before = claim[: match.start()].rstrip()
        if match[0][0].isupper() and before and before[-1] not in ".!?:":
            found |= {word[:5] for word, _, _ in _tokens(match[0]) if len(word) > 2}
    return found


def check_text(claim: str, quote: str, about: str) -> Problem | None:
    """What is wrong with a claim, given its quote and what is known without it.

    `about` holds the place's name, its breadcrumb, and the section: a claim may repeat these.
    """
    if not claim.strip():
        return "empty"
    if _ADDRESS.search(claim):
        return "address"
    if _numbers(claim) - _numbers(quote):
        return "number_not_in_quote"
    # Also the words that say little: "City" is a part of "Mexico City".
    known = {word[:5] for word, _, _ in _tokens(f"{quote} {about}")}
    # The first word of a sentence has a capital anyway, so it is only counted as a word.
    if _names(claim) - known - {word[:5] for word in _COMMON_NAMES}:
        return "name_not_in_quote"
    said = _stems(claim) - _stems(about)
    if said and len(said & _stems(quote)) / len(said) < MIN_SUPPORT:
        return "not_about_quote"
    # "It is not safe" must not become "It is safe".
    if bool(_NEGATION.search(quote)) and not _NEGATION.search(claim) and _drops_a_not(claim, quote):
        return "not_about_quote"
    return None


_COMMON_NAMES = (
    *("celsius", "fahrenheit"),
    *("january", "february", "march", "april", "may", "june", "july", "august", "september"),
    *("october", "november", "december", "monday", "tuesday", "wednesday", "thursday"),
    *("friday", "saturday", "sunday"),
)


def _drops_a_not(claim: str, quote: str) -> bool:
    """Whether a word right behind a "not" of the quote is in the claim without its "not"."""
    said = _stems(claim)
    for match in _NEGATION.finditer(quote):
        if match[0].lower() not in ("not", "no", "never", "without") and "n" not in match[0][-3:]:
            continue
        after = [w[:5] for w, _, _ in _tokens(quote[match.end() :])[:2] if w not in _STOPWORDS]
        if after and after[0] in said:
            return True
    return False


def quote_problem(quote: Quote | None) -> Problem | None:
    if quote is None:
        return "quote_not_found"
    if len(quote.quote.split()) < MIN_QUOTE_WORDS:
        return "quote_too_short"
    return None


def clean_claim(text: str) -> str:
    """One line of plain text that ends like a sentence."""
    text = " ".join(unicodedata.normalize("NFC", text).split()).strip(' *_#-"“”')
    if len(text) > MAX_CLAIM:
        return ""
    return text if not text or text[-1] in ".!?" else f"{text}."


_SENTENCE = re.compile(r"[^\n.!?]+(?:[.!?](?!\s|$)[^\n.!?]*)*[.!?]?")


def best_sentence(question: str, text: str) -> Quote | None:
    """The sentence that shares the most words with the question, for a page without a model."""
    asked = {word for word in _stems(question) if word not in _STOPWORDS}
    best: tuple[float, Quote] | None = None
    for match in _SENTENCE.finditer(text):
        start, end = match.start(), match.end()
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        words = text[start:end].split()
        shared = len(_stems(text[start:end]) & asked)
        if shared < 2 or not 4 <= len(words) <= MAX_QUOTE_WORDS:
            continue
        # A long sentence shares words by chance.
        score = shared / (1 + len(words) / 40)
        if best is None or score > best[0]:
            best = score, Quote(start, end, text[start:end])
    return best[1] if best else None


def overlap(asked: str, text: str) -> int:
    """How many different content words two texts share."""
    return len(_stems(asked) & _stems(text))


def same_name(name: str, text: str) -> bool:
    return f" {normalize(name)} " in f" {normalize(text)} "
