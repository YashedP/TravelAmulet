import argparse
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from travelamulet_ai.search.engine import Version
from travelamulet_ai.search.filters import UnknownRegionError

import run

QUESTIONS = [
    {
        "id": "act-001",
        "kind": "activity",
        "question": "Where can I climb?",
        "constraints": {"region_in": ["Greece", "Hellas"], "region_not_in": ["Athens"]},
        "expected": [{"title": "Kalymnos", "grade": 2}],
        "expected_behaviour": "answer",
    },
    {
        "id": "una-001",
        "kind": "unanswerable",
        "question": "Where are the tigers in Antarctica?",
        "constraints": {},
        "expected": [],
        "expected_behaviour": "decline",
    },
]
JUDGMENTS = [
    {"id": "act-001", "title": "Leonidio", "grade": 1},
    {"id": "act-001", "title": "Athens", "grade": 0},
]
PARENTS = {"Kalymnos": "Dodecanese", "Dodecanese": None, "Leonidio": None, "Athens": None}


def options(**changes):
    defaults = {"split": "dev", "limits": "text", "rerank": 30, "concurrency": 2, "index": None}
    return argparse.Namespace(**defaults | changes)


def ranked(*titles):
    return {
        "places": [{"title": title, "score": 1 - n / 10} for n, title in enumerate(titles)],
        "seconds": 0.1,
        "stage_seconds": {"words": 0.05},
    }


def make_report(**changes):
    answers = {"act-001": ranked("Leonidio", "Dodecanese", "Corfu"), "una-001": ranked("Ross Sea")}
    labels = run.grades(QUESTIONS, JUDGMENTS)
    return run.report(
        Version.HYBRID, options(**changes), QUESTIONS, answers, labels, PARENTS, (1, "small")
    )


def test_judgments_add_labels_and_change_none():
    again = [*JUDGMENTS, {"id": "act-001", "title": "Kalymnos", "grade": 0}]
    labels = run.grades(QUESTIONS, again)
    assert labels["original"]["act-001"] == {"Kalymnos": 2}
    assert labels["pooled"]["act-001"] == {"Kalymnos": 2, "Leonidio": 1, "Athens": 0}


def test_the_report_keeps_label_sets_and_matches_apart():
    report = make_report()
    hits = {name: found["all"]["hit_10"]["mean"] for name, found in report["summary"].items()}
    assert hits == {
        "original / strict": 0,
        "original / family": 1,
        "pooled / strict": 1,
        "pooled / family": 1,
    }
    assert report["summary"]["pooled / strict"]["all"]["questions"] == 1
    assert report["unjudged_in_top_10"] == 2
    assert report["top_score"]["unanswerable"]["p50"] == 1
    assert report["stage_seconds"] == {"words": {"p50": 0.05, "p95": 0.05}}
    assert "| hybrid | all | 1 | 100%" in run.table([report], "pooled / strict")


def test_the_held_out_split_shows_no_single_question():
    assert "questions" in make_report()
    held_out = json.dumps(make_report(split="test"))
    assert "act-001" not in held_out
    assert "Leonidio" not in held_out


@pytest.mark.parametrize(
    ("limits", "expected"), [("text", ([], [])), ("labelled", (["Greece"], ["Athens"]))]
)
def test_labelled_limits_reach_the_search(limits, expected):
    asked = []

    async def search(query):
        if "Hellas" in query.filters.region_in:
            raise UnknownRegionError(["Hellas"])
        asked.append((query.filters.region_in, query.filters.region_not_in))
        return ranked("Kalymnos")

    answers = asyncio.run(
        run.search_all(QUESTIONS[:1], Version.WORDS, options(limits=limits), search)
    )
    assert asked == [expected]
    assert answers["act-001"].get("unknown_regions", []) == (
        ["Hellas"] if limits == "labelled" else []
    )


def test_the_test_split_needs_a_second_yes(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run.py", "--split", "test", "--run"])
    with pytest.raises(SystemExit):
        run.main()
    assert "held out" in capsys.readouterr().err


def test_labels_follow_a_page_that_moved() -> None:
    question = {
        "constraints": {"region_in": ["Barcelona/Gràcia"], "month": [2]},
        "expected": [{"title": "Barcelona/Gràcia", "grade": 2}, {"title": "Lisbon", "grade": 1}],
    }
    judgment = {"id": "x", "title": "Barcelona/Gràcia", "grade": 1}

    (moved,), (judged,) = run.follow_renames([question], [judgment], {"Gràcia", "Lisbon"})
    assert moved["constraints"] == {"region_in": ["Gràcia"], "month": [2]}
    assert [label["title"] for label in moved["expected"]] == ["Gràcia", "Lisbon"]
    assert judged["title"] == "Gràcia"

    # A database from before the move has the old title.
    assert run.follow_renames([question], [judgment], {"Barcelona/Gràcia"})[0] == [question]
