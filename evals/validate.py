"""Check questions.jsonl and judgments.jsonl, and print a summary table.

    python3 -I evals/validate.py                                  # schema, ids, splits, REVIEW.md
    python3 -I evals/validate.py --titles titles.txt              # and every title exists
    python3 -I evals/validate.py --titles titles.txt --dump DUMP  # and every quote is found

Standard library only. The first form needs no data and runs in `make verify`.
"""

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "tools")]
from dump import pages
from wikitext import normalise, parent_of, split_sections

import moves

KINDS = {
    "act": "activity",
    "sea": "season",
    "bud": "budget",
    "saf": "safety",
    "com": "combined",
    "una": "unanswerable",
}
QUESTIONS_PER_KIND = 25
SPLIT_SIZES = {"dev": 100, "test": 50}
MAX_QUOTE_WORDS = 39
REVIEW_PER_KIND = 5
COUNTRY = re.compile(r"\{\{\s*(?:stub|outline|usable|guide|star)country\s*\}\}", re.I)

TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float)}
ANNOTATIONS = {"$schema", "title", "description"}


def schema_errors(value: object, schema: dict, where: str) -> Iterator[str]:
    """Check a value against the JSON Schema keywords that schema.json uses."""
    kind = schema.get("type")
    if kind and (not isinstance(value, TYPES[kind]) or isinstance(value, bool)):
        yield f"{where}: must be of type {kind}"
        return
    for keyword, rule in schema.items():
        if keyword in ANNOTATIONS or keyword in ("type", "properties"):
            continue
        if keyword == "enum":
            if value not in rule:
                yield f"{where}: {value!r} is not one of {rule}"
        elif keyword == "required":
            yield from (f"{where}: {name} is missing" for name in rule if name not in value)
        elif keyword == "additionalProperties" and rule is False:
            unknown = value.keys() - schema.get("properties", {}).keys()
            yield from (f"{where}: unknown field {name}" for name in sorted(unknown))
        elif keyword == "pattern":
            if not re.search(rule, value):
                yield f"{where}: {value!r} does not match {rule}"
        elif keyword in ("minLength", "minItems"):
            if len(value) < rule:
                yield f"{where}: shorter than {rule}"
        elif keyword in ("maxLength", "maxItems"):
            if len(value) > rule:
                yield f"{where}: longer than {rule}"
        elif keyword == "minimum":
            if value < rule:
                yield f"{where}: below {rule}"
        elif keyword == "maximum":
            if value > rule:
                yield f"{where}: above {rule}"
        elif keyword == "uniqueItems":
            if len({json.dumps(item, sort_keys=True) for item in value}) != len(value):
                yield f"{where}: has duplicates"
        elif keyword == "items":
            for index, item in enumerate(value):
                yield from schema_errors(item, rule, f"{where}[{index}]")
        else:
            raise ValueError(f"validate.py does not support the schema keyword {keyword}")
    for name, rule in schema.get("properties", {}).items():
        if name in value:
            yield from schema_errors(value[name], rule, f"{where}.{name}")


def evidence(label: dict) -> list[dict]:
    return [label, *label.get("more_evidence", [])]


def question_errors(question: dict) -> Iterator[str]:
    """Rules that one question must follow and the schema cannot express."""
    where = question["id"]
    if question["kind"] != KINDS[where[:3]]:
        yield f"{where}: the id does not match the kind {question['kind']}"
    constraints = question["constraints"]
    if ("max_budget_usd" in constraints) != ("budget_period" in constraints):
        yield f"{where}: max_budget_usd and budget_period must be set together"

    declines = question["expected_behaviour"] == "decline"
    if declines != (question["kind"] == "unanswerable"):
        yield f"{where}: only unanswerable questions expect a decline"
    if declines and question["expected"]:
        yield f"{where}: a declined question has no expected places"
    if declines and not question["notes"]:
        yield f"{where}: a declined question needs a reason in notes"
    if not declines and not question["expected"]:
        yield f"{where}: needs expected places"
    if not declines and all(label["grade"] != 2 for label in question["expected"]):
        yield f"{where}: needs at least one grade 2 place"

    titles = [label["title"] for label in question["expected"]]
    for title, count in Counter(titles).items():
        if count > 1:
            yield f"{where}: {title} is listed {count} times"
    for title in set(titles) & set(question["near_misses"]):
        yield f"{where}: {title} is both expected and a near miss"
    for label in question["expected"]:
        quotes = [entry["quote"] for entry in evidence(label)]
        if len(set(quotes)) != len(quotes):
            yield f"{where}: {label['title']} repeats a quote"
        for quote in quotes:
            if quote != normalise(quote):
                yield f"{where}: {label['title']} has a quote with extra whitespace"
            if len(quote.split()) > MAX_QUOTE_WORDS:
                yield f"{where}: {label['title']} has a quote over {MAX_QUOTE_WORDS} words"


def set_errors(questions: list[dict]) -> Iterator[str]:
    """Rules about the whole set."""
    for identifier, count in Counter(question["id"] for question in questions).items():
        if count > 1:
            yield f"{identifier}: used {count} times"
    kinds = Counter(question["kind"] for question in questions)
    for kind in KINDS.values():
        if kinds[kind] != QUESTIONS_PER_KIND:
            yield f"{kind}: has {kinds[kind]} questions, not {QUESTIONS_PER_KIND}"
    splits = Counter(question["split"] for question in questions)
    for split, size in SPLIT_SIZES.items():
        if splits[split] != size:
            yield f"{split} split: has {splits[split]} questions, not {size}"
    for kind in KINDS.values():
        held_out = sum(q["kind"] == kind and q["split"] == "test" for q in questions)
        if held_out not in (8, 9):
            yield f"{kind}: has {held_out} test questions, not 8 or 9"


def review_errors(questions: list[dict], review: str) -> Iterator[str]:
    """REVIEW.md must hold five current questions of every kind."""
    listed = re.findall(r"^### ([a-z]{3}-\d{3})$", review, re.M)
    known = {question["id"]: question for question in questions}
    yield from (f"REVIEW.md: {name} is not a question" for name in listed if name not in known)
    counts = Counter(known[name]["kind"] for name in set(listed) if name in known)
    for kind in KINDS.values():
        if counts[kind] != REVIEW_PER_KIND:
            yield f"REVIEW.md: has {counts[kind]} {kind} questions, not {REVIEW_PER_KIND}"
    for name in listed:
        if name in known and known[name]["question"] not in review:
            yield f"REVIEW.md: the text of {name} is out of date"


def judgment_errors(judgments: list[dict], questions: list[dict]) -> Iterator[str]:
    """Pooled judgments add to the labels of the dev split and never change them."""
    known = {question["id"]: question for question in questions}
    for judgment in judgments:
        where = f"{judgment['id']}: judgment of {judgment['title']}"
        question = known.get(judgment["id"])
        if question is None:
            yield f"{where} is for a question that does not exist"
            continue
        if question["split"] != "dev":
            yield f"{where} is for a held-out question"
        if question["expected_behaviour"] == "decline":
            yield f"{where} is for a question without a good answer"
        if judgment["title"] in {label["title"] for label in question["expected"]}:
            yield f"{where} repeats a label of questions.jsonl"
        if ("quote" in judgment, "section" in judgment) != (judgment["grade"] > 0,) * 2:
            yield f"{where} needs a section and a quote exactly when its grade is above 0"
        quote = judgment.get("quote", "")
        if quote != normalise(quote) or len(quote.split()) > MAX_QUOTE_WORDS:
            yield f"{where} has a quote with extra whitespace or over {MAX_QUOTE_WORDS} words"
    pairs = Counter((judgment["id"], judgment["title"]) for judgment in judgments)
    for (name, title), count in pairs.items():
        if count > 1:
            yield f"{name}: {title} is judged {count} times"


def as_labels(judgments: list[dict]) -> list[dict]:
    """Judgments in the shape of questions, so the checks of labels read them too."""
    return [
        {"id": judgment["id"], "expected": [judgment]}
        for judgment in judgments
        if judgment["grade"] > 0
    ]


def rename_errors(renames: dict[str, str]) -> Iterator[str]:
    """renames.json has to lead every title to an end."""
    if list(renames) != sorted(renames):
        yield "renames.json: is not sorted"
    for old in renames:
        at, seen = old, {old}
        while at in renames:
            at = renames[at]
            if at in seen:
                yield f"renames.json: {old} leads back to {at}"
                break
            seen.add(at)


def questions_now(questions: list[dict], judged: list[dict], titles: set[str]) -> list[dict]:
    """Questions and judgments with the titles of this dump, by the rule of every other command."""
    return moves.follow(
        [q | {"constraints": q.get("constraints", {})} for q in questions + judged], [], titles
    )[0]


def title_errors(questions: list[dict], titles: set[str]) -> Iterator[str]:
    for question in questions:
        for label in question["expected"]:
            if label["title"] not in titles:
                yield f"{question['id']}: no article titled {label['title']}"


def near_miss_errors(questions: list[dict], pages_in_dump: set[str]) -> Iterator[str]:
    """A near miss must be a real page. It can be one that search does not keep, such as a
    disambiguation page: "San Lorenzo" is what a made-up San Lorenzo would be mistaken for."""
    for question in questions:
        for title in question["near_misses"]:
            if title not in pages_in_dump:
                yield f"{question['id']}: no page titled {title}"


def quote_errors(questions: list[dict], articles: dict[str, str]) -> Iterator[str]:
    for question in questions:
        for label in question["expected"]:
            wikitext = articles.get(label["title"])
            if wikitext is None:
                yield f"{question['id']}: {label['title']} is not in the dump"
                continue
            sections: dict[str, str] = {}
            for path, text in split_sections(wikitext):
                sections[path] = f"{sections.get(path, '')} {normalise(text)}"
            for entry in evidence(label):
                if entry["quote"] not in sections.get(entry["section"], ""):
                    yield (
                        f"{question['id']}: {label['title']} [{entry['section']}] "
                        f"does not contain: {entry['quote']}"
                    )


def read_dump(dump: Path, used: set[str]) -> tuple[dict[str, str], dict[str, str], set[str]]:
    """Return the wikitext of the used articles, the country each is in, and every page's title."""
    articles: dict[str, str] = {}
    parents: dict[str, str | None] = {}
    countries: set[str] = set()
    for title, wikitext in pages(dump):
        parents[title] = parent_of(wikitext)
        if COUNTRY.search(wikitext):
            countries.add(title)
        if title in used:
            articles[title] = wikitext

    located: dict[str, str] = {}
    for title in used:
        place, seen = title, set()
        while place and place not in seen:
            seen.add(place)
            if place in countries:
                located[title] = place
            place = parents.get(place)
    return articles, located, set(parents)


def summary(questions: list[dict], located: dict[str, str] | None) -> str:
    """The table in README.md. Countries need the dump, so they are left out without it."""
    header = ["Kind", "Questions", "Dev", "Test", "Labels", "Labels per question", "Grade 2"]
    header += ["Distinct places"] + (["Countries"] if located is not None else [])
    lines = [header, ["---"] * len(header)]
    for kind in [*KINDS.values(), "all"]:
        chosen = [question for question in questions if kind in (question["kind"], "all")]
        answered = [question for question in chosen if question["expected"]]
        labels = [label for question in chosen for label in question["expected"]]
        places = {label["title"] for label in labels}
        ideal = sum(label["grade"] == 2 for label in labels)
        row = [
            kind,
            len(chosen),
            sum(question["split"] == "dev" for question in chosen),
            sum(question["split"] == "test" for question in chosen),
            len(labels),
            f"{len(labels) / len(answered):.1f}" if answered else "-",
            f"{ideal / len(labels):.0%}" if labels else "-",
            len(places),
        ]
        if located is not None:
            row.append(len({located[place] for place in places if place in located}))
        lines.append([str(cell) for cell in row])
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def load(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--questions", type=Path, default=HERE / "questions.jsonl")
    parser.add_argument("--judgments", type=Path, default=HERE / "judgments.jsonl")
    parser.add_argument("--review", type=Path, default=HERE / "REVIEW.md")
    parser.add_argument("--titles", type=Path, help="file with one article title per line")
    parser.add_argument("--dump", type=Path, help="enwikivoyage pages-articles .xml.bz2 file")
    arguments = parser.parse_args()

    questions = load(arguments.questions)
    schema = json.loads((HERE / "schema.json").read_text(encoding="utf-8"))
    errors = [
        error
        for number, question in enumerate(questions, start=1)
        for error in schema_errors(question, schema, f"line {number}")
    ]
    judgments = load(arguments.judgments) if arguments.judgments.exists() else []
    schema = json.loads((HERE / "judgments.schema.json").read_text(encoding="utf-8"))
    errors += [
        error
        for number, judgment in enumerate(judgments, start=1)
        for error in schema_errors(judgment, schema, f"judgments line {number}")
    ]
    located = None
    if not errors:
        for question in questions:
            errors += question_errors(question)
        errors += set_errors(questions)
        errors += review_errors(questions, arguments.review.read_text(encoding="utf-8"))
        errors += judgment_errors(judgments, questions)
        errors += rename_errors(moves.read_renames())
        judged = as_labels(judgments)
        if arguments.titles:
            titles = set(arguments.titles.read_text(encoding="utf-8").splitlines())
            # A label keeps its old title. It counts as there when a known move leads to one.
            errors += title_errors(questions_now(questions, judged, titles), titles)
        if arguments.dump:
            used = {
                label["title"] for question in questions + judged for label in question["expected"]
            }
            # Also the titles that the moves lead to: only the dump says which ones it has.
            used |= set(moves.read_renames().values())
            articles, located, every_title = read_dump(arguments.dump, used)
            errors += quote_errors(questions_now(questions, judged, every_title), articles)
            errors += near_miss_errors(questions, every_title)
        print(summary(questions, located))
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if errors:
        print(f"{len(errors)} errors", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
