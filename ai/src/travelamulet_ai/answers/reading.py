"""What a question asks for: limits, wishes, and whether a travel guide can answer it.

Two readers fill the same `Reading`. The one with a model is better at wishes and at questions no
guide can answer. The one without a model works when there is none.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from travelamulet_ai.regions import GENERIC, MONTHS_AND_SEASONS, Mention, Regions, normalize

MAX_NEEDS = 5
MAX_LABEL = 24

type NeedKind = Literal["weather", "guide", "safety"]
type Refusal = Literal[
    "live_information",  # Prices, tables, flights, and queues of today.
    "personal_advice",  # Medical, legal, or visa decisions about one person.
    "not_travel",
    "impossible",  # The question contradicts itself or the world.
    "too_vague",  # Nothing in it tells one place from another: "somewhere nice".
    "unknown_place",  # It is about a place no article mentions.
    "limits_not_met",  # Places were found, and none keeps to the limits.
    "not_in_guide",  # The passages do not answer it.
    "not_supported",  # Places were shown, and too few claims about them held.
]


@dataclass(frozen=True, slots=True)
class Need:
    """One column of the page's table."""

    id: str
    label: str
    kind: NeedKind
    words: str = ""  # The part of the question it came from, copied.


@dataclass(frozen=True, slots=True)
class Reading:
    months: tuple[int, ...] = ()
    region_in: tuple[str, ...] = ()  # Titles, ready for the search limits.
    region_not_in: tuple[str, ...] = ()
    unknown_regions: tuple[str, ...] = ()  # Named in the question, and without an article.
    budget_amount: float | None = None
    budget_currency: str | None = None
    budget_period: Literal["day", "night", "trip", "person"] | None = None
    budget_level: Literal["low", "medium", "high"] | None = None
    trip_days: int | None = None
    traveller: str | None = None
    place_kind: Literal["country", "city", "park", "beach", "island"] | None = None
    temperature: Literal["warm", "cool"] | None = None
    dry: bool = False
    safety: bool = False
    needs: tuple[Need, ...] = ()
    refusal: Refusal | None = None
    # The model thinks that no guide can answer. The passages decide: small models say this easily.
    doubt: Refusal | None = None
    search_text: str = ""
    # Which reader made this, for the trace.
    reader: Literal["model", "rules"] = "rules"

    @property
    def month(self) -> int | None:
        """The one month the page can show."""
        return self.months[0] if self.months else None


# --- Without a model ---------------------------------------------------------------------------

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            "january jan",
            "february feb",
            "march mar",
            "april apr",
            "may",
            "june jun",
            "july jul",
            "august aug",
            "september sept sep",
            "october oct",
            "november nov",
            "december dec",
        ),
        1,
    )
    for name in names.split()
}
_MONTH = re.compile(rf"\b({'|'.join(_MONTHS)})\b\.?", re.IGNORECASE)
_MONTH_RANGE = re.compile(
    rf"\b({'|'.join(_MONTHS)})\b\.?\s*(-|–|to|until|till|through|and)\s*"
    rf"(?:early\s+|mid[- ]?|late\s+)?({'|'.join(_MONTHS)})\b",
    re.IGNORECASE,
)
_BEFORE_MONTH = re.compile(
    r"\b(?:in|of|early|mid|late|end|for|during|this|next|by|around|and|or|to|until|probably)"
    r"[\s-]*$",
    re.IGNORECASE,
)
_SEASONS = {"spring": (3, 4, 5), "summer": (6, 7, 8), "autumn": (9, 10, 11), "winter": (12, 1, 2)}
_SEASON = re.compile(
    r"\b(?:this|next|in|during|over|for)\s+(?:the\s+)?(?:early\s+|late\s+)?"
    r"(spring|summer|autumn|fall|winter)\b",
    re.IGNORECASE,
)
_CURRENCIES = {"$": "USD", "€": "EUR", "£": "GBP"}
_MONEY = re.compile(
    r"([$€£])\s?(\d[\d,]*(?:\.\d+)?)\s?(k\b)?"
    r"|\b(\d[\d,]*(?:\.\d+)?)\s?(usd|dollars?|bucks|eur|euros?|gbp|pounds|quid)\b",
    re.IGNORECASE,
)
_PERIODS: tuple[tuple[str, Literal["day", "night", "trip", "person"]], ...] = (
    (r"^\s*(?:usd\s*)?(?:a|per|/|each|every)\s*(?:day)\b|^\s*daily", "day"),
    (r"^\s*(?:usd\s*)?(?:a|per|/|each)\s*night\b", "night"),
    (r"^\s*(?:usd\s*)?(?:a|per|/|each)\s*(?:person|head)\b|^\s*pp\b", "person"),
)
_REJECTED_PRICE = re.compile(r"\b(?:not|no|isn['’]?t|with|than)\s+(?:an?\s+)?$", re.IGNORECASE)
_LOW = re.compile(
    r"\b(?:cheap(?:er|est|ly)?|budget|affordable|inexpensive|not (?:too )?expensive|broke|hostels?"
    r"|low[- ]cost|low cost of living|shoestring|backpacker prices?|free|good value|basic lodging"
    r"|poor man['’]?s)\b",
    re.IGNORECASE,
)
_HIGH = re.compile(
    r"\b(?:luxur(?:y|ious)|splurge|five[- ]star|5[- ]star|glamorous|blow ?out|high[- ]end"
    r"|money is no object|michelin)\b",
    re.IGNORECASE,
)
_MEDIUM = re.compile(r"\b(?:mid(?:dle)?[- ]?(?:range|budget)|moderate budget)\b", re.IGNORECASE)
_NOT_JUST_BEFORE = re.compile(r"\b(?:not|no|nothing|isn['’]?t)\b[^,.;]{0,18}$", re.IGNORECASE)
_NUMBER_WORDS = {
    **{"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8},
    **{"nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "a": 1, "an": 1, "couple of": 2},
}
_DURATION = re.compile(
    r"(?<!per )(?<!last )\b(\d+|a couple of|couple of|an?|"
    + "|".join(list(_NUMBER_WORDS)[:12])
    + r")"
    r"(?:\s*(?:-|–|to|or)\s*(\d+|[a-z]+))?"
    r"[\s-]+(day|night|week|month)s?\b(?!\s+(?:old|pregnant))",
    re.IGNORECASE,
)
_DAYS = {"day": 1, "night": 1, "week": 7, "month": 30}

_TRAVELLERS: tuple[tuple[str, str], ...] = (
    (r"\bwheelchair\b", "wheelchair user"),
    (
        r"\b(?:gay|lesbian|same[- ]sex|queer|lgbtq?\+?)\s+couple|two (?:wo)?men in a relationship",
        "LGBTQ+ couple",
    ),
    (r"\b(?:gay|lesbian|queer|lgbtq?\+?|pride|trans)\b", "LGBTQ+"),
    (r"\bsolo\b.*\b(?:woman|female|girl)\b|\b(?:woman|female)\b.*\b(?:solo|alone)\b", "solo woman"),
    (r"\bsolo\b|\balone\b|\bby myself\b|\bon my own\b", "solo"),
    (
        r"\b(?:toddlers?|bab(?:y|ies)|small kids|little kids|small children"
        r"|[1-4][- ]?(?:yo|year[- ]old|years? old))\b|\b[1-4] and [1-5] year",
        "family with small children",
    ),
    (r"\b(?:kids?|child(?:ren)?|famil(?:y|ies)|aged \d+)\b", "family with children"),
    (r"\b(?:digital nomads?|work(?:ing)? remotely|remote work)\b", "digital nomad"),
    (r"\b(?:honeymoon|couple(?! of)|my (?:wife|husband|girlfriend|boyfriend|partner))\b", "couple"),
    (r"\b(?:parents|grandparents|elderly|retired|seniors?)\b", "older traveller"),
)
_PLACE_KINDS: tuple[tuple[str, Literal["country", "city", "park", "beach", "island"]], ...] = (
    (r"\bparks?\b", "park"),
    (r"\bislands?\b", "island"),
    (r"\bbeach(?:es)?\b", "beach"),
    (r"\b(?:cit(?:y|ies)|towns?|villages?)\b", "city"),
    (r"\bcountr(?:y|ies)\b", "country"),
)
_WARM = re.compile(r"\b(?:warm|hot|sunny|heat)\b", re.IGNORECASE)
_HATED = re.compile(r"\b(?:hate|not|too|no|avoid|nothing|without)\s+(?:the\s+)?$", re.IGNORECASE)
# "Hot springs" and "sunny side up" are not weather.
_NOT_WEATHER = re.compile(r"^\s+(?:springs?|spots?|pools?|tubs?|baths?|air|food|drinks?)", re.I)
_DRY = re.compile(
    r"\b(?:dry|no rain|without rain|avoid(?:ing)? (?:the )?(?:rain|monsoon|rainy season)|sunny)\b",
    re.IGNORECASE,
)
_WEATHER = re.compile(
    r"\b(?:warm|hot|heat|cold|cool|mild|sun(?:ny|shine)?|weather|temperatures?|climate|freezing"
    r"|chilly|tropical|spring all year)\b",
    re.IGNORECASE,
)
_RAIN = re.compile(
    r"\b(?:dry|rain\w*|wet|monsoon|humid\w*|showers|sun(?:ny|shine)?)\b", re.IGNORECASE
)
_SAFETY = re.compile(
    r"\b(?:safe(?:st|r|ty|ly)?|crime|dangerous|alone at night|lgbtq?\+?|gay|nervous about)\b",
    re.IGNORECASE,
)

# Questions a guide cannot answer, by their form. Kept few and strict: a wrong refusal costs a
# visitor more than a page of search results that miss.
_REFUSALS: tuple[tuple[Refusal, re.Pattern[str]], ...] = (
    (
        "live_information",
        re.compile(
            r"\b(?:tonight|right now|an hour ago|this (?:mon|tues|wednes|thurs|fri|satur|sun)day"
            r"|tomorrow|currently open|today)\b"
            r"|\bthis week\b(?=.*\?)|\bwhich gate\b"
            r"|\b(?:flight|train)\b.*\b(?:cancel+ed|delayed)\b"
            r"|\blast (?:week|month)\b.*\?",
            re.IGNORECASE,
        ),
    ),
    (
        "personal_advice",
        re.compile(
            r"\b(?:which|what) (?:\w+ ){0,2}(?:tablets?|pills?|vaccines?|medication)\b"
            r"|\bshould i take\b.*\b(?:tablets?|pills?)\b"
            r"|\b(?:dui|criminal record|conviction|overstay(?:ed)?)\b"
            r"|\bwill\b.*\b(?:border control|immigration|customs)\b.*\blet me\b",
            re.IGNORECASE,
        ),
    ),
)


# "in Wakanda", "a village called San Lorenzo de Vistamar"
_NAMED = re.compile(
    r"\b(?:in|of|to|around|near|visit|called|named)\s+(?:the\s+)?"
    r"([A-Z][\w'’-]+(?:\s+(?:(?:de|del|la|le|of|da|do)\s+)?[A-Z][\w'’-]+)*)"
)


def _unknown_names(question: str, regions: Regions) -> tuple[str, ...]:
    """Names in the place of a region that no article has."""
    found = []
    for match in _NAMED.finditer(question):
        words = match[1].split()
        known = any(
            normalize(" ".join(words[a:b])) in MONTHS_AND_SEASONS
            or normalize(" ".join(words[a:b])) in GENERIC
            or regions.resolve(" ".join(words[a:b]))
            for a in range(len(words))
            for b in range(a + 1, len(words) + 1)
            # A part of a longer name can be a place by chance: "San Lorenzo".
            if b - a == len(words) or len(words) == 2
        )
        if not known and not _MONTH.fullmatch(words[0]) and not match[1].isupper():
            found.append(match[1])
    return tuple(dict.fromkeys(found))


# Words that ask for the state of things at this moment.
_NOW = re.compile(
    r"\b(?:now|today|tonight|tomorrow|yesterday|current(?:ly)?|latest|live|ago|open(?:ing)? hours"
    r"|(?:this|last|next|past) (?:week|month|year|hour|\w+day)"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day"
    r"|gate|available|availability|booked|cancel+ed|delayed)\b",
    re.IGNORECASE,
)


# Words that fit every place and every trip. A question of nothing else fits them all. Kept to words
# without any doubt: "cheap", "warm", and "quiet" already say something.
_SAY_NOTHING = frozenset(
    (
        *("a", "an", "the", "this", "that", "it", "there", "some", "any", "all", "one", "new"),
        *("i", "we", "me", "my", "us", "our", "you", "your", "s", "d", "m", "re", "ve", "ll", "t"),
        *("is", "are", "am", "be", "do", "does", "don", "can", "could", "should", "would", "will"),
        *("where", "what", "which", "when", "how", "who", "to", "for", "of", "in", "on", "at"),
        *("and", "or", "with", "about", "go", "going", "see", "visit", "visiting", "travel"),
        *("traveling", "travelling", "trip", "trips", "holiday", "holidays", "vacation"),
        *("vacations", "destination", "destinations", "place", "places", "somewhere", "anywhere"),
        *("everywhere", "something", "anything", "world", "next", "time", "good", "nice", "great"),
        *("best", "better", "top", "beautiful", "lovely", "amazing", "wonderful", "perfect"),
        *("ideal", "interesting", "fun", "pretty", "popular", "favorite", "favourite", "cool"),
        *("really", "very", "most", "recommend", "recommendation", "recommendations", "suggest"),
        *("suggestion", "suggestions", "idea", "ideas", "please", "tell", "show", "give", "find"),
        *("help", "looking", "want", "need", "like", "love", "surprise", "special", "spend"),
    )
)


def _fits_anywhere(question: str, mentions: Sequence[Mention]) -> bool:
    words = normalize(question).replace("'", " ").split()
    return not mentions and bool(words) and all(word in _SAY_NOTHING for word in words)


def read_with_rules(question: str, regions: Regions) -> Reading:
    """Read a question without a model. Unsure means unset: a wrong limit hides good places."""
    mentions = regions.mentions(question)
    region_in, region_not_in, _ = split_mentions(question, mentions, regions)
    amount, currency, period = _budget(question)
    traveller = next((name for p, name in _TRAVELLERS if re.search(p, question, re.I)), None)
    weather = _asks_for_warmth(question)
    refusal = next((name for name, p in _REFUSALS if p.search(question)), None)
    if refusal is None and _fits_anywhere(question, mentions):
        refusal = "too_vague"
    return Reading(
        months=_months(question),
        region_in=region_in,
        region_not_in=region_not_in,
        unknown_regions=_unknown_names(question, regions),
        budget_amount=amount,
        budget_currency=currency,
        budget_period=period,
        budget_level=None if amount else _level(question),
        trip_days=_trip_days(question),
        traveller=traveller,
        place_kind=next((k for p, k in _PLACE_KINDS if re.search(p, question, re.I)), None),
        temperature="warm" if weather else None,
        dry=_DRY.search(question) is not None,
        safety=_SAFETY.search(question) is not None,
        refusal=refusal,
        search_text=_without_origins(question, mentions),
    )


def split_mentions(
    question: str, mentions: Sequence[Mention], regions: Regions
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Titles to stay inside, titles to stay out of, and titles that cannot be a limit."""
    inside = dict.fromkeys(m.title for m in mentions if m.role == "in")
    outside = dict.fromkeys(m.title for m in mentions if m.role == "out")
    soft = tuple(title for title in inside if not regions.can_limit(title))
    hard = [title for title in inside if regions.can_limit(title) and title not in outside]
    if not re.search(r"\bincl", question, re.IGNORECASE):
        # "Tokyo, Japan" means Tokyo.
        hard = [t for t in hard if not any(regions.is_inside(o, t) for o in hard if o != t)]
    return tuple(hard), tuple(outside), soft


def _months(question: str) -> tuple[int, ...]:
    found: dict[int, None] = {}
    for match in _MONTH_RANGE.finditer(question):
        first, last = _MONTHS[match[1].lower()], _MONTHS[match[3].lower()]
        between = re.search(r"\bbetween\s+$", question[: match.start()], re.IGNORECASE)
        if match[2].lower() == "and" and not between:
            continue
        month = first
        while month != last:
            found[month] = None
            month = month % 12 + 1
        found[last] = None
    for match in _MONTH.finditer(question):
        word = match[1]
        # "May" and "march" are also a verb and a walk, "mar" and "sep" a typing error.
        if word.lower() in ("may", "march", "mar", "sep", "jun", "jul", "dec", "jan", "apr"):
            sure = _BEFORE_MONTH.search(question[: match.start()])
            if not sure and not (word[0].isupper() and match.start() > 0):
                continue
        found[_MONTHS[word.lower()]] = None
    if not found and (season := _SEASON.search(question)):
        name = season[1].lower().replace("fall", "autumn")
        return _SEASONS[name]
    return tuple(found)


def _budget(
    question: str,
) -> tuple[float | None, str | None, Literal["day", "night", "trip", "person"] | None]:
    for match in _MONEY.finditer(question):
        before, after = question[: match.start()], question[match.end() :]
        if _REJECTED_PRICE.search(before):
            continue
        amount = float((match[2] or match[4]).replace(",", "")) * (1000 if match[3] else 1)
        currency = _CURRENCIES.get(match[1] or "")
        if currency is None:
            unit = (match[5] or "").lower()
            currency = "EUR" if unit.startswith("eur") else "USD"
            currency = "GBP" if unit in ("gbp", "pounds", "quid") else currency
        period = next((name for p, name in _PERIODS if re.search(p, after, re.I)), "trip")
        return amount, currency, period
    return None, None, None


def _level(question: str) -> Literal["low", "medium", "high"] | None:
    if _MEDIUM.search(question):
        return "medium"
    for pattern, level in ((_HIGH, "high"), (_LOW, "low")):
        for match in pattern.finditer(question):
            if not _NOT_JUST_BEFORE.search(question[: match.start()]):
                return level  # type: ignore[return-value]
    # "Not a luxury camp" is a wish for less.
    return "low" if _HIGH.search(question) else None


def _trip_days(question: str) -> int | None:
    if re.search(r"\blong weekend\b", question, re.IGNORECASE):
        return 4
    for match in _DURATION.finditer(question):
        first, last, unit = match[1].lower(), match[2], match[3].lower()
        before = question[: match.start()]
        if first in ("a", "an") and not re.search(r"\bfor\s+$", before, re.IGNORECASE):
            continue
        if re.search(r"(?:per|under|[$€£])\s*$", before) or re.search(r"\bage", before[-8:]):
            continue
        count = _count(last) or _count(first)
        if count:
            return count * _DAYS[unit]
    return None


def _count(word: str | None) -> int | None:
    if word is None:
        return None
    if word.isdigit():
        return int(word)
    return _NUMBER_WORDS.get(word.lower().removeprefix("a ") if len(word) > 2 else word.lower())


def _asks_for_warmth(question: str) -> bool:
    return any(
        not _HATED.search(question[: match.start()])
        and not _NOT_WEATHER.search(question[match.end() :])
        and not re.search(r"\bdry or\s+$", question[: match.start()])
        for match in _WARM.finditer(question)
    )


def _without_origins(question: str, mentions: Sequence[Mention]) -> str:
    """The question for search. A city someone only flies from would find itself."""
    text = question
    for mention in reversed(mentions):
        if mention.role == "origin":
            text = text[: mention.start] + text[mention.end :]
    return " ".join(text.split()) or question


# --- With a model ------------------------------------------------------------------------------

_Name = Annotated[str, Field(max_length=80)]


class NeedRead(BaseModel):
    words: str = Field(max_length=120, description="The part of the question, copied exactly")
    label: str = Field(max_length=60, description="A column heading of 1 to 3 words")
    kind: Literal["weather", "safety", "guide"] = Field(
        description="weather: temperature or rain. safety: crime or feeling welcome. "
        "guide: everything else"
    )


class QuestionRead(BaseModel):
    """The structured reply of the model that reads the question."""

    thought: str = Field(
        max_length=400,
        description="One short sentence: what is asked, and whether a printed travel guide could "
        "answer it",
    )
    verdict: Literal[
        "answerable", "live_information", "personal_advice", "not_travel", "impossible"
    ]
    months: list[Annotated[int, Field(ge=1, le=12)]] = Field(max_length=12)
    regions: list[_Name] = Field(
        max_length=8, description="Areas the trip must be in, as named in the question"
    )
    not_regions: list[_Name] = Field(max_length=8, description="Areas the person rules out")
    budget_amount: float | None = Field(ge=0, description="Only the most they want to pay")
    budget_currency: Literal["USD", "EUR", "GBP", "other"] | None
    budget_period: Literal["day", "night", "trip", "person"] | None
    budget_level: Literal["low", "medium", "high"] | None = Field(
        description="A budget in words, such as cheap or luxury. null when there is a number"
    )
    trip_days: int | None = Field(ge=1, le=730)
    traveller: (
        Literal[
            "solo",
            "solo woman",
            "couple",
            "LGBTQ+",
            "LGBTQ+ couple",
            "family with children",
            "family with small children",
            "wheelchair user",
            "digital nomad",
            "older traveller",
            "friends",
        ]
        | None
    )
    place_kind: Literal["country", "city", "park", "beach", "island"] | None
    temperature: Literal["warm", "cool"] | None
    dry: bool = Field(description="True when they want little rain")
    needs: list[NeedRead] = Field(
        max_length=MAX_NEEDS,
        description="What each place will be compared by, most important first",
    )


def finish_reading(question: str, read: QuestionRead, regions: Regions) -> Reading:
    """Check what the model read against the question and against the list of places.

    The rules read the question too. A region, a "not", or a month that they are sure of is kept
    when the model missed it: these are the limits whose loss costs most.
    """
    rules = read_with_rules(question, regions)
    unknown: list[str] = []

    def titles(names: Sequence[str]) -> list[str]:
        found: list[str] = []
        for name in names:
            if title := regions.resolve(name):
                found.append(title)
            elif name[:1].isupper() and name in question:
                # A region the visitor did not write is the model's guess and is dropped, and so is
                # one that is no name, such as "same country".
                unknown.append(name)
        return found

    outside = list(dict.fromkeys([*titles(read.not_regions), *rules.region_not_in]))
    named = set(_question_regions(question, regions))
    inside = [
        title
        for title in titles(read.regions)
        # Something the visitor only flies from, or that the model made up, is no limit.
        if title in named and title not in outside
    ]
    inside = list(dict.fromkeys([*inside, *(t for t in rules.region_in if t not in outside)]))
    hard = [t for t in inside if regions.can_limit(t)]
    if not re.search(r"\bincl", question, re.IGNORECASE):
        hard = [t for t in hard if not any(regions.is_inside(o, t) for o in hard if o != t)]

    months = tuple(dict.fromkeys(rules.months or read.months))
    amount = read.budget_amount or None
    if amount is not None and not _is_written(amount, question):
        amount = None
    refusal: Refusal | None = None
    doubt: Refusal | None = "impossible" if read.verdict == "impossible" else None
    if read.verdict == "live_information" and not _NOW.search(question):
        # "Lowest crime" and "cheapest permit" sound like today's figures, and guides have them.
        doubt = "live_information"
    elif read.verdict not in ("answerable", "impossible"):
        refusal = read.verdict
    # A wish the visitor did not write would rule places out by their climate.
    about_weather = _WEATHER.search(question) is not None
    weather = (read.temperature if about_weather else None) or rules.temperature
    needs = _needs(
        question,
        # "In Kenya" is a limit and not something to compare places in Kenya by.
        [n for n in read.needs if regions.resolve(n.words) is None],
        has_month=bool(months),
    )
    return replace(
        rules,
        months=months,
        region_in=tuple(hard),
        region_not_in=tuple(outside),
        unknown_regions=tuple(dict.fromkeys([*unknown, *rules.unknown_regions])),
        budget_amount=amount,
        budget_currency=read.budget_currency if amount else None,
        budget_period=(read.budget_period or rules.budget_period or "trip") if amount else None,
        budget_level=None if amount else read.budget_level or rules.budget_level,
        trip_days=read.trip_days or rules.trip_days,
        traveller=rules.traveller or read.traveller,
        place_kind=read.place_kind or rules.place_kind,
        temperature=weather,
        dry=(read.dry and _RAIN.search(question) is not None) or rules.dry,
        safety=rules.safety or any(need.kind == "safety" for need in needs),
        needs=needs,
        refusal=refusal,
        doubt=doubt,
        reader="model",
    )


def _question_regions(question: str, regions: Regions) -> list[str]:
    """Every region the question names, also as "Christmas in Bavaria's towns" does."""
    words = normalize(question).split()
    found = []
    for start in range(len(words)):
        for length in range(1, 7):
            name = " ".join(words[start : start + length]).removesuffix("'s")
            if title := regions.resolve(name):
                found.append(title)
    origins = {m.title for m in regions.mentions(question) if m.role == "origin"}
    return [title for title in found if title not in origins]


def _is_written(amount: float, question: str) -> bool:
    numbers = {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", question)}
    return amount in numbers or amount / 1000 in numbers


def _needs(question: str, read: Sequence[NeedRead], *, has_month: bool) -> tuple[Need, ...]:
    needs: list[Need] = []
    for need in read:
        words = _find(need.words, question)
        label = _label(need.label) or _label(words)
        # A heading has to come from the question: it is shown to the reader as theirs.
        if not label or not (words or _share_a_word(label, question)):
            continue
        kind: NeedKind = need.kind
        if kind == "weather" and (not has_month or any(n.kind == "weather" for n in needs)):
            kind = "guide"
        id_ = _slug(label)
        if id_ and all(id_ != n.id for n in needs):
            needs.append(Need(id_, label, kind, words))
    if not needs:
        needs = [Need("fits", "What the guide says", "guide")]
    return tuple(needs[:MAX_NEEDS])


def _find(words: str, question: str) -> str:
    """The words as they stand in the question, or nothing."""
    words = words.strip(" .,;:!?\"'")
    at = question.casefold().find(words.casefold()) if len(words) > 1 else -1
    # casefold() can change the length, so check before cutting.
    found = question[at : at + len(words)] if at >= 0 else ""
    return found if found.casefold() == words.casefold() else ""


def _label(text: str) -> str:
    text = " ".join(re.sub(r"[^\w\s'’&+/$€£,.-]", " ", text).split()).strip(" .,-/")
    if len(text) > MAX_LABEL:
        text = text[: MAX_LABEL + 1].rsplit(" ", 1)[0][:MAX_LABEL].rstrip(" ,.-/&")
    if re.search(r"\w\.\w{2,}|www|http|\d{5,}", text, re.IGNORECASE):
        return ""
    return text[:1].upper() + text[1:]


def _slug(label: str) -> str:
    plain = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:40]


def _share_a_word(label: str, question: str) -> bool:
    asked = {word[:5] for word in normalize(question).split()}
    return any(len(word) > 2 and word[:5] in asked for word in normalize(label).split())


@dataclass(frozen=True, slots=True)
class Phrase:
    text: str
    need_id: str | None = field(default=None)


def phrases(question: str, needs: Sequence[Need]) -> list[Phrase]:
    """The question cut at the words of the needs. Joined, the pieces are the question."""
    spans: list[tuple[int, int, str]] = []
    for need in needs:
        at = question.find(need.words) if need.words else -1
        end = at + len(need.words)
        if at >= 0 and all(end <= s or at >= e for s, e, _ in spans):
            spans.append((at, end, need.id))
    pieces: list[Phrase] = []
    done = 0
    for start, end, id_ in sorted(spans):
        if start > done:
            pieces.append(Phrase(question[done:start]))
        pieces.append(Phrase(question[start:end], id_))
        done = end
    if done < len(question):
        pieces.append(Phrase(question[done:]))
    return pieces
