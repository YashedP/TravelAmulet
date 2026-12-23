"""Write REVIEW.md: five random questions of every kind for a person to check.

python3 -I evals/tools/review.py
"""

import json
import random
from pathlib import Path

EVALS = Path(__file__).resolve().parents[1]
SEED = 20261223
PER_KIND = 5

INTRODUCTION = f"""\
# Questions to review

Thirty questions, five of each kind, picked at random with seed {SEED} by
[`tools/review.py`](tools/review.py). For each one, ask:

1. Would a real person type this?
2. Does each quote support the place as an answer?
3. Is an obvious good place missing? Only places Wikivoyage supports count.

Tick one box per question and write a few words when you disagree. **2** is an
ideal answer and **1** a reasonable one. Quotes are from Wikivoyage, see
[ATTRIBUTION.md](ATTRIBUTION.md).
"""


def entry(question: dict) -> str:
    lines = [f"### {question['id']}", "", f"> {question['question']}", ""]
    for label in question["expected"]:
        quotes = [label["quote"]] + [extra["quote"] for extra in label.get("more_evidence", [])]
        text = " / ".join(quotes).replace("*", r"\*")
        lines.append(f"- **{label['grade']}** {label['title']}: {text}")
    if question["expected_behaviour"] == "decline":
        lines.append("- Expected: say there is no good answer.")
        lines.append(f"- Must not be offered as the answer: {', '.join(question['near_misses'])}")
    if question["notes"]:
        lines += ["", f"Note: {question['notes']}"]
    lines += ["", "- [ ] agree", "- [ ] disagree, because:"]
    return "\n".join(lines)


def main() -> None:
    lines = (EVALS / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    questions = [json.loads(line) for line in lines]
    generator = random.Random(SEED)  # noqa: S311
    parts = [INTRODUCTION]
    for kind in dict.fromkeys(question["kind"] for question in questions):
        pool = [question for question in questions if question["kind"] == kind]
        chosen = sorted(generator.sample(pool, PER_KIND), key=lambda question: question["id"])
        parts.append(f"## {kind.capitalize()}\n")
        parts += [entry(question) + "\n" for question in chosen]
    (EVALS / "REVIEW.md").write_text("\n".join(parts), encoding="utf-8")


if __name__ == "__main__":
    main()
