import bz2
import copy
import json
import sys
from pathlib import Path

import pytest

EVALS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EVALS), str(EVALS / "tools")]

from wikitext import parent_of, split_sections

import validate

SCHEMA = json.loads((EVALS / "schema.json").read_text(encoding="utf-8"))

ANSWER = {
    "id": "act-001",
    "kind": "activity",
    "question": "Where can I climb by the sea?",
    "constraints": {"month": [2], "max_budget_usd": 50, "budget_period": "day"},
    "expected": [
        {
            "title": "Cliff Bay",
            "grade": 2,
            "section": "Do > Climbing",
            "quote": "Cliff Bay has forty bolted routes above the beach.",
        }
    ],
    "expected_behaviour": "answer",
    "near_misses": [],
    "notes": "",
    "split": "dev",
}
DECLINE = {
    **ANSWER,
    "id": "una-001",
    "kind": "unanswerable",
    "constraints": {},
    "expected": [],
    "expected_behaviour": "decline",
    "near_misses": ["Cliff Bay"],
    "notes": "A live price.",
}

WIKITEXT = """{{pagebanner|x.jpg}}
'''Cliff Bay''' is a town in [[Cliffland]].

==Do==
===Climbing===
Cliff Bay has [[Rock climbing|forty bolted routes]]
above the beach.<ref>A book</ref>
* {{do | name=Bay Climbers | url=https://example.com | price={{USD|20}} | content=Day trips. }}
{{IsPartOf|Cliffland}}
"""
COUNTRY = "'''Cliffland''' is a country. {{IsPartOf|Europe}} {{guidecountry}}"


def errors_of(question):
    return [*validate.schema_errors(question, SCHEMA, "q"), *validate.question_errors(question)]


@pytest.fixture
def dump(tmp_path):
    def page(title, body, extra=""):
        return (
            f"<page><title>{title}</title><ns>0</ns>{extra}"
            f"<revision><text>{body.replace('<', '&lt;')}</text></revision></page>"
        )

    xml = (
        '<mediawiki xmlns="http://www.mediawiki.org/xml/export-0.11/">'
        + page("Cliff Bay", WIKITEXT)
        + page("Cliffland", COUNTRY)
        + page("Old Bay", "#REDIRECT [[Cliff Bay]]", '<redirect title="Cliff Bay" />')
        + "</mediawiki>"
    )
    path = tmp_path / "dump.xml.bz2"
    path.write_bytes(bz2.compress(xml.encode()))
    return path


@pytest.mark.parametrize("question", [ANSWER, DECLINE])
def test_accepts_a_correct_question(question):
    assert errors_of(question) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "act-1"}, "does not match"),
        ({"kind": "season"}, "does not match the kind"),
        ({"split": "train"}, "is not one of"),
        ({"question": 5}, "must be of type string"),
        ({"extra": 1}, "unknown field extra"),
        ({"constraints": {"month": [13]}}, "above 12"),
        ({"constraints": {"month": [2, 2]}}, "has duplicates"),
        ({"constraints": {"max_budget_usd": 5}}, "must be set together"),
        ({"constraints": {"weather": "warm"}}, "unknown field weather"),
        ({"expected": []}, "needs expected places"),
        ({"expected": ANSWER["expected"] * 2}, "is listed 2 times"),
        ({"near_misses": ["Cliff Bay"]}, "both expected and a near miss"),
        ({"expected_behaviour": "decline"}, "only unanswerable questions"),
    ],
)
def test_rejects_a_wrong_question(change, message):
    assert any(message in error for error in errors_of({**ANSWER, **change}))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"grade": 3}, "is not one of"),
        ({"grade": 1}, "at least one grade 2"),
        ({"quote": "word " * 40 + "end"}, "over 39 words"),
        ({"quote": "two  spaces in a quote"}, "extra whitespace"),
        ({"more_evidence": [{"section": "Do", "quote": ANSWER["expected"][0]["quote"]}]}, "repeat"),
    ],
)
def test_rejects_a_wrong_label(change, message):
    question = copy.deepcopy(ANSWER)
    question["expected"][0].update(change)
    assert any(message in error for error in errors_of(question))


def test_rejects_a_missing_field():
    question = {name: value for name, value in ANSWER.items() if name != "notes"}
    assert list(validate.schema_errors(question, SCHEMA, "q")) == ["q: notes is missing"]


def test_refuses_schema_keywords_it_does_not_know():
    with pytest.raises(ValueError, match="oneOf"):
        list(validate.schema_errors("x", {"oneOf": []}, "q"))


def test_reports_repeated_ids_and_wrong_sizes():
    errors = list(validate.set_errors([ANSWER, ANSWER]))
    assert "act-001: used 2 times" in errors
    assert "activity: has 2 questions, not 25" in errors
    assert "test split: has 0 questions, not 50" in errors


def test_reports_unknown_titles():
    # The near miss of DECLINE is not an article to search, and need not be.
    errors = list(validate.title_errors([ANSWER, DECLINE], {"Cliffland"}))
    assert errors == ["act-001: no article titled Cliff Bay"]


def test_a_near_miss_is_a_page_of_the_dump(dump):
    *_, titles = validate.read_dump(dump, set())
    assert list(validate.near_miss_errors([DECLINE], titles)) == []
    invented = {**DECLINE, "near_misses": ["Nowhere"]}
    assert list(validate.near_miss_errors([invented], titles)) == [
        "una-001: no page titled Nowhere"
    ]


JUDGMENT = {"id": "act-001", "title": "Cliffland", "grade": 0}
GOOD = {**JUDGMENT, "grade": 1, "section": "Lead", "quote": "Cliffland is a country."}


def judgment_errors_of(*judgments):
    schema = json.loads((EVALS / "judgments.schema.json").read_text(encoding="utf-8"))
    errors = [e for j in judgments for e in validate.schema_errors(j, schema, "j")]
    return errors or list(validate.judgment_errors(judgments, [ANSWER, DECLINE]))


def test_accepts_judgments(dump):
    assert judgment_errors_of(JUDGMENT) == judgment_errors_of(GOOD) == []
    labels = validate.as_labels([GOOD])
    articles, *_ = validate.read_dump(dump, {"Cliffland"})
    assert list(validate.quote_errors(labels, articles)) == []
    wrong = validate.as_labels([{**GOOD, "quote": "Cliffland is an island."}])
    assert len(list(validate.quote_errors(wrong, articles))) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"grade": 3}, "is not one of"),
        ({"grade": 2}, "exactly when its grade"),
        ({**GOOD, "grade": 0}, "exactly when its grade"),
        ({"title": "Cliff Bay"}, "repeats a label"),
        ({"id": "act-999"}, "does not exist"),
        ({"id": "una-001"}, "without a good answer"),
        ({"reason": "because"}, "unknown field"),
    ],
)
def test_rejects_a_wrong_judgment(change, message):
    assert any(message in error for error in judgment_errors_of({**JUDGMENT, **change}))


def test_rejects_a_repeated_and_a_held_out_judgment():
    assert "act-001: Cliffland is judged 2 times" in judgment_errors_of(JUDGMENT, JUDGMENT)
    held_out = [{**ANSWER, "split": "test"}]
    errors = list(validate.judgment_errors([JUDGMENT], held_out))
    assert errors == ["act-001: judgment of Cliffland is for a held-out question"]


def test_reports_a_review_file_that_is_out_of_date():
    errors = list(validate.review_errors([ANSWER], "### act-001\n\n> Old text\n\n### act-002\n"))
    assert "REVIEW.md: act-002 is not a question" in errors
    assert "REVIEW.md: the text of act-001 is out of date" in errors


def test_finds_quotes_and_countries_in_a_dump(dump):
    articles, located, _ = validate.read_dump(dump, {"Cliff Bay"})
    assert located == {"Cliff Bay": "Cliffland"}
    assert list(validate.quote_errors([ANSWER], articles)) == []


@pytest.mark.parametrize(
    "change",
    [
        {"quote": "Cliff Bay has fifty bolted routes above the beach."},
        {"section": "See"},
        {"title": "Old Bay"},
    ],
)
def test_reports_a_quote_that_is_not_in_the_article(dump, change):
    question = copy.deepcopy(ANSWER)
    question["expected"][0].update(change)
    articles, *_ = validate.read_dump(dump, {"Cliff Bay", "Old Bay"})
    assert len(list(validate.quote_errors([question], articles))) == 1


def test_plain_text_keeps_words_and_drops_markup():
    sections = dict(split_sections(WIKITEXT))
    assert sections["Lead"] == "Cliff Bay is a town in Cliffland."
    assert sections["Do > Climbing"].endswith("Bay Climbers. Day trips. $20.")
    assert "book" not in sections["Do > Climbing"]
    assert parent_of(WIKITEXT) == "Cliffland"


def test_summary_counts_labels_and_countries():
    table = validate.summary([ANSWER, DECLINE], {"Cliff Bay": "Cliffland"})
    assert "| all | 2 | 2 | 0 | 1 | 1.0 | 100% | 1 | 1 |" in table
    assert "Countries" not in validate.summary([ANSWER], None)
