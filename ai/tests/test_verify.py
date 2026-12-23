import pytest

from travelamulet_ai.answers.verify import best_sentence, check_text, clean_claim, find_quote

TEXT = (
    "Ton Sai — “the climbers’ beach” — has over 700 bolted routes.\n"
    "Rooms start at $25 a night in the low season. The café is closed in May; "
    "it is not safe to swim here in August."
)


@pytest.mark.parametrize(
    ("quote", "found"),
    [
        ("has over 700 bolted routes", "has over 700 bolted routes"),
        ('Ton Sai - "the climbers\' beach"', "Ton Sai — “the climbers’ beach"),
        ("ROOMS  start at\n$25 a night", "Rooms start at $25 a night"),
        ("The cafe is closed in May", "The café is closed in May"),
        ("Rooms start ... in the low season", "in the low season"),
        ("$25 a night", "$25 a night"),
        (
            "Rooms start at $25 a night in the season",
            "Rooms start at $25 a night in the",
        ),
        ("has more than 700 bolted routes", None),
        ("bolted routes over 700", None),
        ("", None),
        ("...", None),
    ],
)
def test_a_quote_is_found_with_its_offsets(quote: str, found: str | None) -> None:
    result = find_quote(quote, TEXT)
    if found is None:
        assert result is None
        return
    assert result is not None
    assert result.quote == found
    assert TEXT[result.start : result.end] == found


def test_offsets_count_code_points() -> None:
    text = "🏝️🏝️ Quiet beach with soft sand, says Zoë."
    result = find_quote("soft sand, says Zoe", text)
    assert result is not None
    assert text[result.start : result.end] == result.quote == "soft sand, says Zoë"


@pytest.mark.parametrize(
    ("claim", "quote", "problem"),
    [
        ("There are over 700 bolted routes.", "has over 700 bolted routes", None),
        ("There are over 900 bolted routes.", "has over 700 bolted routes", "number_not_in_quote"),
        ("Routes number 1,200.", "with 1200 routes", None),
        ("It has two beaches.", "It has 2 beaches with sand", None),
        ("It has three beaches.", "It has 2 beaches with sand", "number_not_in_quote"),
        ("Climb with Basecamp Tonsai.", "good climbing on limestone", "name_not_in_quote"),
        ("The climbing at Ton Sai is good.", "good climbing on limestone", None),
        ("Book climbing at climb.example.com", "good climbing", "address"),
        ("Climbing: call +66 81 234 5678.", "climbing 66 81 234 5678", "address"),
        ("See [climbing](x) here.", "good climbing", "address"),
        ("Mexico City is a hub for nomads.", "Mexico City is popular with nomads", None),
        ("Cheap casino bonus for everyone.", "good climbing on limestone", "not_about_quote"),
        ("It is safe to swim here.", "it is not safe to swim here", "not_about_quote"),
        ("It is not safe to swim here.", "it is not safe to swim here", None),
        ("", "good climbing on limestone", "empty"),
    ],
)
def test_a_claim_says_no_more_than_its_quote(claim: str, quote: str, problem: str | None) -> None:
    assert check_text(claim, quote, "Ton Sai Asia > Thailand > Ton Sai Do > Climbing") == problem


def test_a_claim_is_one_plain_line() -> None:
    assert clean_claim("  **Good\n climbing** ") == "Good climbing."
    assert clean_claim("x" * 300) == ""


def test_the_best_sentence_is_marked_without_a_model() -> None:
    found = best_sentence("cheap rooms at night in low season", TEXT)
    assert found is not None
    assert found.quote == "Rooms start at $25 a night in the low season."
    assert TEXT[found.start : found.end] == found.quote
    assert best_sentence("penguins", TEXT) is None
