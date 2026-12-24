import json
from pathlib import Path

from travelamulet_ai.answers.reading import read_with_rules
from travelamulet_ai.regions import Regions

QUESTIONS = Path(__file__).resolve().parents[1] / "questions.jsonl"


def test_no_development_question_with_an_answer_is_too_vague():
    questions = [json.loads(line) for line in QUESTIONS.read_text(encoding="utf-8").splitlines()]
    answered = [q for q in questions if q["split"] == "dev" and q["kind"] != "unanswerable"]
    assert len(answered) == 84
    # Without any place names, the rule has the least to hold on to.
    vague = [q["id"] for q in answered if read_with_rules(q["question"], Regions([])).refusal]
    assert vague == []
