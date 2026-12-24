"""The reader without a model, and the checks behind the one with a model."""

import pytest

from travelamulet_ai.answers.reading import (
    Need,
    NeedRead,
    QuestionRead,
    finish_reading,
    phrases,
    read_with_rules,
)
from travelamulet_ai.regions import Regions

# id, title, kind, parent. Enough of the real tree for the questions below.
_PLACES = [
    ("Europe", "continent", None),
    ("Asia", "continent", None),
    ("Africa", "continent", None),
    ("North America", "continent", None),
    ("South America", "continent", None),
    ("Southeast Asia", "region", "Asia"),
    ("East Asia", "region", "Asia"),
    ("Japan", "country", "East Asia"),
    ("Tokyo", "city", "Japan"),
    ("Tokyo (prefecture)", "region", "Japan"),
    ("Kyoto", "city", "Japan"),
    ("Shibuya", "district", "Tokyo"),
    ("Arashiyama", "district", "Kyoto"),
    ("Thailand", "country", "Southeast Asia"),
    ("Central (Thailand)", "region", "Thailand"),
    ("Spain", "country", "Europe"),
    ("Madrid", "city", "Spain"),
    ("Greece", "country", "Europe"),
    ("Croatia", "country", "Europe"),
    ("France", "country", "Europe"),
    ("Nice", "city", "France"),
    ("Germany", "country", "Europe"),
    ("Central Europe", "region", "Europe"),
    ("Eastern Europe", "region", "Europe"),
    ("United Kingdom", "country", "Europe"),
    ("Reading (England)", "city", "United Kingdom"),
    ("London", "city", "United Kingdom"),
    ("London/Soho", "district", "London"),
    ("Morocco", "country", "Africa"),
    ("Sahel", "region", "Africa"),
    ("United States", "country", "North America"),
    ("Chicago", "city", "United States"),
    ("Chicago/Loop", "district", "Chicago"),
    ("Mexico", "country", "North America"),
    ("Georgia (country)", "country", "Asia"),
    ("Georgia (state)", "region", "United States"),
    ("Côte d'Ivoire", "country", "Africa"),
    *((f"Village {n}", "city", "Central Europe") for n in range(6)),
    *((f"Hamlet {n}", "city", "Eastern Europe") for n in range(6)),
    *((f"Beach {n}", "city", "Thailand") for n in range(6)),
]


@pytest.fixture(scope="module")
def regions() -> Regions:
    return Regions((title, title, kind, parent) for title, kind, parent in _PLACES)


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("Southeast Asia", "Southeast Asia"),
        ("SE Asia", "Southeast Asia"),
        ("south-east asia", "Southeast Asia"),
        ("the Alps", "Alps"),
        ("Latin America", "Latin America"),
        ("Scandinavia", "Scandinavia"),
        ("the Med", "Mediterranean Sea"),
        ("Georgia", "Georgia (country)"),
        ("Tokyo", "Tokyo"),
        ("Cote d'Ivoire", "Côte d'Ivoire"),
        ("ivory coast", "Côte d'Ivoire"),
        ("U.K.", "United Kingdom"),
        ("Central", None),
        ("the West", None),
        ("Wakanda", None),
        ("", None),
    ],
)
def test_a_name_resolves_to_an_article(regions: Regions, name: str, title: str | None) -> None:
    assert regions.resolve(name) == title


@pytest.mark.parametrize(
    ("question", "inside", "outside"),
    [
        ("Best climbing in Southeast Asia?", ["Southeast Asia"], []),
        ("skiing in the Alps", ["Alps"], []),
        ("Skiing, but not the Alps", [], ["Alps"]),
        ("Ghost towns outside North America", [], ["North America"]),
        ("anywhere but europe please", [], ["Europe"]),
        ("cherry blossom in Japan but NOT tokyo or kyoto", ["Japan"], ["Tokyo", "Kyoto"]),
        ("a small town in Spain, outside Madrid", ["Spain"], ["Madrid"]),
        ("beach that isn't Greece or Croatia prices", [], ["Greece", "Croatia"]),
        ("Ski somewhere, Alps prices are insane", [], ["Alps"]),
        (
            "Where in Europe (not the UK, done those) for steam trains",
            ["Europe"],
            ["United Kingdom"],
        ),
        ("a cheap week somewhere like Greece", ["Greece"], []),
        ("like Greece but cheaper", [], ["Greece"]),
        ("warm beach, flying from London or Chicago", [], []),
        ("Escaping a grey European January", [], []),
        ("central or eastern Europe in winter", ["Central Europe", "Eastern Europe"], []),
        ("Middle East or North Africa? No, East or Southeast Asia", None, []),
        ("somewhere nice, I am reading a lot", [], []),
        ("three days in Nice", ["Nice"], []),
        ("take us to a quiet beach", [], []),
        ("My US insurance covers nothing. Dentist in Mexico?", ["Mexico"], []),
        ("with kids in Tokyo, Japan", ["Tokyo"], []),
        ("villages in the Sahel", [], []),
        ("hiking in May", [], []),
    ],
)
def test_the_rules_read_where_and_where_not(
    regions: Regions, question: str, inside: list[str] | None, outside: list[str]
) -> None:
    reading = read_with_rules(question, regions)

    if inside is not None:
        assert list(reading.region_in) == inside
    assert list(reading.region_not_in) == outside


@pytest.mark.parametrize(
    ("question", "months"),
    [
        ("somewhere warm in February", (2,)),
        ("two weeks in Jan", (1,)),
        ("July or August", (7, 8)),
        ("between November and February", (11, 12, 1, 2)),
        ("june-august trip", (6, 7, 8)),
        ("this summer", (6, 7, 8)),
        ("I may march to the beach", ()),
        ("first week of May", (5,)),
        ("feels like spring all year", ()),
    ],
)
def test_the_rules_read_months(regions: Regions, question: str, months: tuple[int, ...]) -> None:
    assert read_with_rules(question, regions).months == months


def test_the_rules_read_money_and_time(regions: Regions) -> None:
    trip = read_with_rules("under $1,500 for a week, safe to go alone", regions)
    assert (trip.budget_amount, trip.budget_currency, trip.budget_period) == (1500, "USD", "trip")
    assert (trip.trip_days, trip.traveller, trip.safety) == (7, "solo", True)

    daily = read_with_rules("3 months on about $25 a day", regions)
    assert (daily.budget_amount, daily.budget_period, daily.trip_days) == (25, "day", 90)

    # A price that somebody does not want to pay is not a limit.
    refused = read_with_rules("a camp in the dunes, not a €500 luxury camp", regions)
    assert (refused.budget_amount, refused.budget_level) == (None, "low")


@pytest.mark.parametrize(
    ("question", "temperature", "dry"),
    [
        ("warm and dry in November", "warm", True),
        ("hot springs in the snow", None, False),
        ("I hate heat", None, False),
        ("not too hot", None, False),
    ],
)
def test_the_rules_read_the_weather(
    regions: Regions, question: str, temperature: str | None, dry: bool
) -> None:
    reading = read_with_rules(question, regions)
    assert (reading.temperature, reading.dry) == (temperature, dry)


@pytest.mark.parametrize(
    ("question", "refusal"),
    [
        ("Is there a free table tonight?", "live_information"),
        ("Which gate is my replacement flight leaving from?", "live_information"),
        ("Which malaria tablets should I take?", "personal_advice"),
        ("I have a DUI, will border control let me in?", "personal_advice"),
        ("Where are the best malaria-free safaris?", None),
        ("Which towns have a medicine museum?", None),
        ("Is a week in Greece this summer cheap?", None),
    ],
)
def test_the_rules_refuse_only_by_form(
    regions: Regions, question: str, refusal: str | None
) -> None:
    assert read_with_rules(question, regions).refusal == refusal


def test_an_invented_place_is_noticed(regions: Regions) -> None:
    assert read_with_rules("sights in Wakanda?", regions).unknown_regions == ("Wakanda",)
    named = read_with_rules("a village called San Lorenzo de Vistamar", regions)
    assert named.unknown_regions == ("San Lorenzo de Vistamar",)
    assert read_with_rules("sights in Spain in June", regions).unknown_regions == ()


@pytest.mark.parametrize(
    ("question", "vague"),
    [
        ("somewhere nice", True),
        ("Where should I go on holiday?", True),
        ("What's a good place to visit?", True),
        ("Best places in the world!", True),
        ("somewhere nice in July", False),
        ("somewhere cheap", False),
        ("nice beaches", False),
        ("where to go in Nice", False),
        ("Где красиво?", False),
        ("???", False),
    ],
)
def test_only_a_question_without_any_wish_is_too_vague(
    regions: Regions, question: str, vague: bool
) -> None:
    assert (read_with_rules(question, regions).refusal == "too_vague") is vague


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("Thialand", "Thailand"),
        ("Moroco", "Morocco"),
        ("Scandanavia", "Scandinavia"),
        ("Gorgia", "Georgia"),
        ("Wakanda", None),
        ("Nise", None),  # Too short to be sure.
        ("Village", None),
        ("Beach 7", None),  # As close to six others.
    ],
)
def test_a_misspelled_name_finds_its_place(regions: Regions, name: str, title: str | None) -> None:
    assert regions.closest(name) == title


def _read(**changes: object) -> QuestionRead:
    empty: dict[str, object] = {
        **dict.fromkeys(
            ("budget_amount", "budget_currency", "budget_period", "budget_level", "trip_days")
        ),
        **dict.fromkeys(("traveller", "place_kind", "temperature")),
        "thought": "",
        "verdict": "answerable",
        "months": [],
        "regions": [],
        "not_regions": [],
        "dry": False,
        "needs": [],
    }
    return QuestionRead.model_validate(empty | changes)


def test_the_model_cannot_add_a_limit_that_nobody_asked_for(regions: Regions) -> None:
    question = "Warm beach in February, flying from London"
    read = _read(regions=["Thailand", "London"], months=[2], budget_amount=900)

    reading = finish_reading(question, read, regions)

    assert reading.region_in == ()
    assert reading.budget_amount is None
    assert reading.months == (2,)


def test_the_model_cannot_add_a_wish_for_weather(regions: Regions) -> None:
    read = _read(temperature="warm", dry=True)
    invented = finish_reading("Museums in Spain in June", read, regions)
    assert (invented.temperature, invented.dry) == (None, False)
    asked = finish_reading("Spain in June without monsoon, not freezing", read, regions)
    assert (asked.temperature, asked.dry) == ("warm", True)


@pytest.mark.parametrize(
    ("question", "refusal", "doubt"),
    [
        ("Which islands have the lowest crime?", None, "live_information"),
        ("What does a room in Madrid cost this Friday?", "live_information", None),
    ],
)
def test_live_information_needs_a_word_about_now(
    regions: Regions, question: str, refusal: str | None, doubt: str | None
) -> None:
    reading = finish_reading(question, _read(verdict="live_information"), regions)
    assert (reading.refusal, reading.doubt) == (refusal, doubt)


def test_only_a_name_can_be_an_unknown_region(regions: Regions) -> None:
    question = "Safari then a beach, same country, in Narnia"
    reading = finish_reading(question, _read(regions=["same country", "Narnia"]), regions)
    assert reading.unknown_regions == ("Narnia",)


def test_the_rules_keep_a_not_that_the_model_missed(regions: Regions) -> None:
    question = "Christmas markets in December, not Germany"
    reading = finish_reading(question, _read(regions=["Germany"]), regions)

    assert reading.region_in == ()
    assert reading.region_not_in == ("Germany",)
    assert reading.months == (12,)


def test_needs_become_columns(regions: Regions) -> None:
    question = "Somewhere warm in February with good climbing, safe to go alone."
    needs = [
        NeedRead(words="warm in February", label="Warm in February", kind="weather"),
        NeedRead(words="Good climbing", label="Climbing", kind="guide"),
        NeedRead(words="safe to go alone", label="Safe alone www.evil.example", kind="safety"),
        NeedRead(words="not in the question", label="Casino bonus", kind="guide"),
        NeedRead(words="good climbing", label="Climbing", kind="guide"),
    ]

    reading = finish_reading(question, _read(needs=needs), regions)

    assert [(n.id, n.label, n.kind) for n in reading.needs] == [
        ("warm-in-february", "Warm in February", "weather"),
        ("climbing", "Climbing", "guide"),
        ("safe-alone", "Safe alone", "safety"),
    ]
    pieces = phrases(question, reading.needs)
    assert "".join(piece.text for piece in pieces) == question
    assert [p.need_id for p in pieces if p.need_id] == [n.id for n in reading.needs]


def test_weather_needs_a_month(regions: Regions) -> None:
    needs = [NeedRead(words="warm", label="Warm", kind="weather")]
    reading = finish_reading("somewhere warm", _read(needs=needs), regions)
    assert [n.kind for n in reading.needs] == ["guide"]


def test_phrases_survive_overlaps_and_odd_letters() -> None:
    question = "İstanbul’da ucuz ☕ kahve ve deniz"
    needs = (
        Need("a", "A", "guide", "ucuz ☕ kahve"),
        Need("b", "B", "guide", "kahve ve"),
        Need("c", "C", "guide", "absent"),
    )
    pieces = phrases(question, needs)
    assert "".join(piece.text for piece in pieces) == question
    assert [piece.need_id for piece in pieces] == [None, "a", None]
