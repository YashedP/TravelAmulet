"""Give the labels the titles that places have today. Every command here goes through `follow`.

    cd ai
    export DATABASE_URL=postgres://...                    # read only is enough
    uv run python -I ../evals/moves.py                   # what is new in the database
    uv run python -I ../evals/moves.py --write           # put them in renames.json

A page keeps its content when it moves, so a label follows it. Nobody chooses a place here: a
place's page address in our database is made from its first title and never changes, so a label's
old title still leads to the page. `questions.jsonl` and `judgments.jsonl` stay as they are.

Standard library only, except for reading the database: `validate.py` needs nothing installed.
"""

import argparse
import json
import os
import sys
from collections.abc import Container, Iterable, Mapping
from pathlib import Path

HERE = Path(__file__).resolve().parent
RENAMES = HERE / "renames.json"

# A page keeps the address that `give_place_slug` made from its first title, with its number at the
# end when that was taken. The last part is the log of moves that came with the live updates: it
# holds the title a page had before. Each part joins on equal values, or it would run for minutes.
MOVES = """
WITH old AS MATERIALIZED (
    SELECT title, slug_of(title) AS slug FROM unnest(%(titles)s::text[]) AS named(title)
)
SELECT old.title, p.title FROM old JOIN places p ON p.slug = old.slug
WHERE p.title <> old.title
UNION
SELECT old.title, p.title FROM old JOIN places p
    ON left(p.slug, -length('-' || p.page_id)) = old.slug
WHERE p.slug LIKE '%%-' || p.page_id AND p.title <> old.title
UNION
SELECT c.title, p.title FROM article_changes c JOIN places p ON p.page_id = c.page_id
WHERE c.change_key LIKE 'log:%%' AND p.title <> c.title
"""


def read_renames() -> dict[str, str]:
    return json.loads(RENAMES.read_text(encoding="utf-8"))


def follow(
    questions: list[dict],
    judgments: list[dict],
    titles: Container[str],
    renames: Mapping[str, str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """The questions and judgments with the titles in `titles`, where a move explains them.

    A title that exists is never replaced, so data from before a move works as well.
    """
    known = read_renames() if renames is None else renames

    def now(title: str) -> str:
        at, seen = title, {title}
        while at not in titles:
            at = known.get(at, title)
            if at in seen:
                return title
            seen.add(at)
        return at

    renamed = []
    for question in questions:
        limits = {
            name: [now(title) for title in value] if name.startswith("region_") else value
            for name, value in question["constraints"].items()
        }
        expected = [label | {"title": now(label["title"])} for label in question["expected"]]
        renamed.append(question | {"constraints": limits, "expected": expected})
    return renamed, [judgment | {"title": now(judgment["title"])} for judgment in judgments]


def missing(questions: list[dict], judgments: list[dict], titles: Container[str]) -> list[str]:
    """Labelled places that are not there, after `follow`."""
    asked = {question["id"] for question in questions}
    labelled = {label["title"] for question in questions for label in question["expected"]}
    labelled |= {j["title"] for j in judgments if j["id"] in asked}
    return sorted(title for title in labelled if title not in titles)


def named(questions: Iterable[dict], judgments: Iterable[dict]) -> set[str]:
    """Every title that the files name."""
    found = {judgment["title"] for judgment in judgments}
    for question in questions:
        found |= {label["title"] for label in question["expected"]}
        for name in ("region_in", "region_not_in"):
            found |= set(question["constraints"].get(name, []))
    return found


def with_moves(connection, renames: Mapping[str, str], names: Iterable[str]) -> dict[str, str]:
    """`renames`, and what the database's own record adds to it. Old entries stay: a database that
    is loaded again from a newer dump has forgotten them."""
    there = {title for (title,) in connection.execute("SELECT title FROM places")}
    known = [*({*renames, *names} - there)]
    found = dict(renames)
    for old, new in sorted(connection.execute(MOVES, {"titles": known}).fetchall()):
        # Another page can have taken the old title, and then a label with it is not stale.
        if old not in there:
            found[old] = new
    return dict(sorted(found.items()))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--write", action="store_true", help="change renames.json")
    options = parser.parse_args()
    if not os.environ.get("DATABASE_URL"):
        parser.error("DATABASE_URL is not set")
    import psycopg

    from validate import load

    questions, judgments = (load(HERE / f"{name}.jsonl") for name in ("questions", "judgments"))
    before = read_renames()
    with psycopg.connect(os.environ["DATABASE_URL"]) as connection:
        after = with_moves(connection, before, named(questions, judgments))
        titles = {title for (title,) in connection.execute("SELECT title FROM places")}
    changed = {old: new for old, new in after.items() if before.get(old) != new}
    for old, new in changed.items():
        print(f"{old} -> {new}")
    left = missing(*follow(questions, judgments, titles, after), titles)
    print(f"{len(changed)} new moves, and {len(left)} labelled places that are not there: {left}")
    if options.write and changed:
        text = json.dumps(after, ensure_ascii=False, indent=1)
        RENAMES.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {RENAMES}")
    elif changed:
        print("Nothing was written. Add --write.")
    return 1 if left else 0


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
