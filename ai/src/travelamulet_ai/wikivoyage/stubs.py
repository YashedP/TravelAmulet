"""Finds passages that only point somewhere else, such as "See the Districts articles for listings."

They match a question by their heading and say nothing about it. Every sentence has to be such a
pointer. "See the warning on the Mali page" stays: that there is a warning is worth knowing.
"""

import re

# With its passage in the table `passage_flags`, which search leaves out.
STUB = "stub"

_LEAD = r"^\W*(?:for [^.]{1,80}, )?(?:(?:please|also|and|or|just|simply) )*"
_POINT = r"(?:see|refer to|check|consult|look (?:at|in|under|up)|go to)\b(?: also)?"
# "Districts" are articles too, and "Lasem District" is a place.
_ARTICLE = (
    r"\b(?:articles?|pages?|guides?|listings?|districts|district sections?|sections?|phrasebook"
    r"|individual destinations)\b"
)
_FOR_MORE = (
    r" for (?:(?:more|further|general|specific|all|other|detailed|full|the) )*"
    r"(?:details|information|info|listings|suggestions|options|places|hotels|restaurants)\b"
)
_POINTER = re.compile(
    rf"{_LEAD}{_POINT}(?:[^.:]{{0,140}}{_ARTICLE}[^.:]{{0,120}}"
    rf"|[^.:]{{1,60}}{_FOR_MORE}[^.:]{{0,80}}"
    # "See Seoul (Connect)." and "See above."
    r"|\s[^.:(]{1,60} \((?:by |get |stay )?[a-z]+\)|\s(?:above|below))"
    r"[.!)]*$",
    re.IGNORECASE,
)
# Something outside the guide, or something that matters by itself.
_SAYS_MORE = re.compile(r"\b(?:warnings?|web ?sites?|web ?pages?|tourist|office)\b", re.IGNORECASE)
_HEADING = re.compile(r"^[^\n]{1,60}:$", re.MULTILINE)
_SENTENCES = re.compile(r"(?<=[.!)])\s+|\n+")
LONGEST = 600


def is_stub(text: str) -> bool:
    """Whether every sentence of a passage only names another place to read."""
    if len(text) > LONGEST or _SAYS_MORE.search(text):
        return False
    sentences = [s for s in _SENTENCES.split(_HEADING.sub("", text)) if s.strip()]
    return bool(sentences) and all(_POINTER.search(sentence) for sentence in sentences)
