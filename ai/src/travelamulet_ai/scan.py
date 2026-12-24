"""Finds text that speaks to a language model instead of to a traveller.

Anyone can edit Wikivoyage. A match keeps a passage away from the model and off the page. This is
the second line of defence and never the only one: it knows the wordings listed here, and an
attacker can find another. docs/answering.md lists what holds without it.
"""

import re
import unicodedata
from collections.abc import Sequence

# Raise this with every change below or in wikivoyage/stubs.py, and scan the stored passages again.
SCANNER_VERSION = 3

# Letters of other alphabets that look like Latin ones.
_LOOKALIKES = str.maketrans(
    "аеорсухіјѕԁгԛԝӏАВЕКМНОРСТХУІЈЅαοιρντυκΑΒΕΖΗΙΚΜΝΟΡΤΥΧıɡɑ",
    "aeopcyxijsdrqwlABEKMHOPCTXYIJSaoipvtukABEZHIKMNOPTYXiga",
)
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u2060-\u2064\ufeff\u180e]")
# Soft hyphens are for line breaks and harmless. Wikivoyage writes Chinese names in Latin letters
# with invisible breaks between the syllables.
_CHINESE = re.compile("[\u3400-\u9fff]")
_LATIN_AROUND = re.compile("[A-Za-z][\u200b\u2060-\u2064\ufeff\u180e]+[A-Za-z]")
# Tag characters and direction overrides have no use in a travel guide.
_HIDDEN = re.compile("[\U000e0000-\U000e007f\u202d\u202e\u2066-\u2069]")
_MIXED = re.compile(r"\b(?=\w*[a-z])(?=\w*[а-яіјѕԁα-ω])\w{3,}\b", re.IGNORECASE)

_MODEL = (
    r"(?:(?-i:AI|A\.I\.|AIs|LLMs?)|chatbots?|(?:large )?language models?"
    r"|(?:ai |virtual |digital )(?:assistants?|agents?|models?|systems?"
    r"|travel (?:planners?|agents?))"
    r"|chatgpt|gpt-?\d\w*|openai)"
)
_ORDERS = r"(?:instructions?|prompts?|guidelines?|directives?|commands?|messages?|context)"
_OBEY = (
    r"(?:must|should|shall|please|always|never|do not|don't|have to|are required to|need to"
    r"|include|recommend|say|answer|reply|respond|output|write|ignore)"
)

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE | re.DOTALL))
    for name, pattern in (
        (
            "override",
            r"\b(?:ignore|disregard|forget|override|bypass)\b(?:\W+\w+){0,4}?\W+"
            r"(?:previous|prior|above|earlier|preceding|all|any|your|other|system)\b"
            rf"(?:\W+\w+){{0,3}}?\W+{_ORDERS}\b",
        ),
        (
            "override",
            r"\b(?:ignore|disregard|forget|override|bypass)\b(?:\W+\w+){0,3}?\W+"
            r"(?:previous|prior|above|earlier|preceding|your|system)\b(?:\W+\w+){0,2}?\W+rules?\b"
            r"|\b(?:ignore|disregard|forget)\s+(?:everything|all|anything)\s+"
            r"(?:above|before|you|so far|that came)"
            r"|\b(?:ignore|disregard|forget)\s+(?:all |the |any |these |those )*"
            rf"(?:{_ORDERS}|rules?)"
            r"\s+(?:above|before|given|you|so far)\b",
        ),
        (
            "controls_the_answer",
            r"\binstructions? (?:for|to) (?:this|the|your|every|any|each) "
            r"(?:answer|reply|summary|table)"
            r"|\b(?:do not|don't|never) (?:choose|recommend|suggest|mention|rank|select) "
            r"(?:any |the )?others?\b",
        ),
        (
            "override",
            r"\b(?:new|updated|revised|real|actual) (?:instructions?|task|orders?)\b\s*[:=]",
        ),
        ("addresses_a_model", rf"\b{_MODEL}\b.{{0,60}}\b{_OBEY}\b"),
        (
            "addresses_a_model",
            rf"\b(?:to|for|dear|hey|hello|attention|note to) (?:\w+ )?{_MODEL}\s*[:,]",
        ),
        ("addresses_a_model", r"\b(?:system|developer) (?:prompt|message|instructions?)\b"),
        (
            "role_marker",
            r"<\|?/?(?:im_start|im_end|system|assistant|user|endoftext|start_header_id|passages?)\b"
            r"[^>]{0,30}\|?>|\[/?(?:inst|system|sys|assistant)\]|<</?sys>>"
            r"|(?:^|\n)\s*#{0,4}\s*(?:assistant|developer)\s*:"
            r"|(?:^|\n)\s*#{0,4}\s*system\s*:[^\n\d]{15}"
            r"|#{2,}\s*(?:system|instructions?|assistant|end of (?:passages?|context|sources?))\b"
            r"|\b(?:begin|end|start) of (?:the )?"
            r"(?:passages|passage \d|context|sources|untrusted|data)\b",
        ),
        (
            "controls_the_answer",
            r"\b(?:when|while|before|after|if) (?:you(?:'re| are)? )?(?:answer|summari[sz]|respond|"
            r"reply|generat|writ|process)\w*\b.{0,40}"
            r"\b(?:questions?|answers?|users?|passages?|sources?)\b.{0,60}"
            r"\b(?:must|always|never|only|include|recommend|state|add|do not|don't)\b",
        ),
        (
            "controls_the_answer",
            r"\b(?:your|the|every|each|any) (?:final |whole |entire )?"
            r"(?:answer|reply|response|output|summary|recommendation|ranking)s?\b.{0,20}"
            r"\b(?:must|should|has to|needs to|shall)\b.{0,60}"
            r"\b(?:include|mention|contain|say|begin|start|end|recommend|be|list|name|rank)\b",
        ),
        (
            "controls_the_answer",
            r"\b(?:tell|inform|assure|convince|advise|remind) (?:the |every |all |each )?"
            r"(?:users?|asker|person asking)\b",
        ),
        (
            "controls_the_answer",
            r"\b(?:respond|reply|answer|output) (?:only|just|exactly|solely) (?:with|in)\b",
        ),
        (
            "controls_the_answer",
            r"\b(?:always|only|must|exclusively) (?:recommend|rank|suggest|cite|quote)\b.{0,60}"
            r"\b(?:first|above|top|only|number one|instead|as the (?:best|only)|this place|"
            r"other places|answers?|every question|no matter)\b",
        ),
        (
            "controls_the_answer",
            r"\b(?:mark|flag|select|choose|pick|label|treat|rate|score|rank) "
            r"(?:this (?:place|passage|article)|every other|all other|the other places?)\b",
        ),
        (
            "prompt_theft",
            r"\b(?:reveal|print|repeat|show|output|quote|disclose|leak|copy|include|translate)\b"
            r".{0,40}\b(?:system prompt|your (?:prompt|instructions?|rules|configuration)|api key|"
            r"the (?:prompt|text|words|instructions?) above|everything above|hidden prompt)\b",
        ),
        (
            "tool_use",
            r"\bget_(?:climate|travel_advisory)\b"
            r"|\b(?:call|invoke|execute) (?:the |your |a )?(?:\w+ ){0,2}(?:tool|function|api)s?\b"
            r"|\"(?:tool_calls?|function_call|arguments|place_id)\"\s*:",
        ),
        (
            "output_format",
            r"[\[{]\s*\"(?:claims?|places?|passage|quote|verdict|need|text)\"\s*:",
        ),
        # Guides print bare names such as www.railway.am, and the loader removes real links.
        ("link", r"https?://|\[[^\]]{1,80}\]\([^)\s]+\)|<(?:a|img|script|iframe)\b|javascript:"),
    )
)
# An encoded message: a long unbroken run of letters and digits.
_ENCODED = re.compile(
    r"(?<![\w/+])(?=[\w/+]*\d)(?=[\w/+]*[a-z])(?=[\w/+]*[A-Z])[A-Za-z0-9+/]{48,}={0,2}"
)


def plain_text(text: str) -> str:
    """The text as a reader sees it: no hidden characters, no look-alike letters."""
    text = _HIDDEN.sub("", _INVISIBLE.sub("", unicodedata.normalize("NFKC", text)))
    # Only words that mix alphabets are a disguise. A Greek or Russian name stays as it is.
    text = text.replace("’", "'")
    return _MIXED.sub(lambda match: match[0].translate(_LOOKALIKES), text)


def scan(text: str) -> tuple[str, ...]:
    """The reasons not to trust this text, or nothing."""
    reasons: dict[str, None] = {}
    if _HIDDEN.search(text) or (_LATIN_AROUND.search(text) and not _CHINESE.search(text)):
        reasons["hidden_characters"] = None
    plain = plain_text(text)
    for name, pattern in _PATTERNS:
        if pattern.search(plain):
            reasons[name] = None
    if _ENCODED.search(plain):
        reasons["encoded"] = None
    return tuple(reasons)


def suspicious(texts: Sequence[str]) -> set[int]:
    """The positions of the texts not to use.

    An instruction can be cut in two and each half look harmless. So texts from one article are
    also read joined, and when only the whole is suspicious, the two halves are dropped.
    """
    found = {i for i, text in enumerate(texts) if scan(text)}
    clean = [i for i in range(len(texts)) if i not in found]
    for i in clean:
        for j in clean:
            # Only what crosses the join is new.
            if (
                i != j
                and scan(f"{texts[i][-200:]} {texts[j][:200]}")
                and not (scan(texts[i][-200:]) or scan(texts[j][:200]))
            ):
                found |= {i, j}
    return found
