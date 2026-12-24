import json
import os
import sys
from pathlib import Path

import pytest

EVALS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EVALS), str(EVALS / "tools")]

import moves
import validate

QUESTION = {
    "id": "x",
    "constraints": {"region_in": ["Barcelona/Gràcia"], "month": [2]},
    "expected": [{"title": "Barcelona/Gràcia", "grade": 2}, {"title": "Lisbon", "grade": 1}],
}
JUDGMENT = {"id": "x", "title": "Barcelona/Gràcia", "grade": 1}


def test_labels_follow_a_page_that_moved() -> None:
    there = {"Gràcia", "Lisbon"}
    (moved,), (judged,) = moves.follow([QUESTION], [JUDGMENT], there)
    assert moved["constraints"] == {"region_in": ["Gràcia"], "month": [2]}
    assert [label["title"] for label in moved["expected"]] == ["Gràcia", "Lisbon"]
    assert judged["title"] == "Gràcia"
    assert moves.missing([moved], [judged], there) == []
    assert moves.missing([QUESTION], [JUDGMENT], there) == ["Barcelona/Gràcia"]


def test_data_from_before_the_move_keeps_the_old_title() -> None:
    there = {"Barcelona/Gràcia", "Lisbon"}
    assert moves.follow([QUESTION], [JUDGMENT], there) == ([QUESTION], [JUDGMENT])


def test_a_page_can_move_twice_and_a_circle_ends() -> None:
    def ends(renames: dict[str, str], there: set[str]) -> str:
        return moves.follow([], [{"id": "x", "title": "A"}], there, renames)[1][0]["title"]

    assert ends({"A": "B", "B": "C"}, {"C"}) == "C"
    assert ends({"A": "B", "B": "C"}, {"B", "C"}) == "B"
    assert ends({"A": "B", "B": "A"}, {"C"}) == "A"
    assert ends({"A": "B"}, {"C"}) == "A"
    assert list(validate.rename_errors({"A": "B", "B": "A"}))
    assert list(validate.rename_errors({"B": "C", "A": "B"})) == ["renames.json: is not sorted"]


def test_the_validator_accepts_a_label_whose_page_moved() -> None:
    now = validate.questions_now([QUESTION], [], {"Gràcia", "Lisbon"})
    assert list(validate.title_errors(now, {"Gràcia", "Lisbon"})) == []
    assert QUESTION["expected"][0]["title"] == "Barcelona/Gràcia"


@pytest.mark.skipif(
    not os.environ.get("TRAVELAMULET_POSTGRES_TEST_DSN"), reason="needs a test database"
)
def test_the_database_knows_what_moved() -> None:
    import psycopg

    migrations = EVALS.parent / "internal" / "db" / "migrations" / "postgres" / "012_public_api.sql"
    slug_of = migrations.read_text(encoding="utf-8").split("CREATE FUNCTION slug_of")[1]
    slug_of = "CREATE FUNCTION slug_of" + slug_of.split("$$;")[0] + "$$;"
    with psycopg.connect(os.environ["TRAVELAMULET_POSTGRES_TEST_DSN"]) as connection:
        connection.execute("CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public")
        connection.execute("CREATE SCHEMA moves_test")
        connection.execute("SET search_path TO moves_test")
        connection.execute(slug_of)
        connection.execute("CREATE TABLE places (page_id bigint, title text, slug text)")
        connection.execute(
            "CREATE TABLE article_changes (change_key text, page_id bigint, title text)"
        )
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO places VALUES (%s, %s, %s)",
                [
                    (1, "Gràcia", "barcelona-gracia"),
                    (2, "Twice moved", "first-name-2"),
                    (3, "Old Town", "old-town"),
                    (4, "Lisbon", "lisbon"),
                    (5, "New Quarter", "quarter"),
                    (6, "Quarter", "quarter-6"),
                ],
            )
        connection.execute(
            "INSERT INTO article_changes VALUES ('log:9', 3, 'Vieux'), ('rev:8', 4, 'x')"
        )
        names = {"Barcelona/Gràcia", "First name", "Lisbon", "Quarter", "Nowhere"}
        known = {"Before the dump": "Gone", "First name": "Second name"}
        found = moves.with_moves(connection, known, names)
        connection.rollback()
    assert found == {
        "Barcelona/Gràcia": "Gràcia",
        "Before the dump": "Gone",
        "First name": "Twice moved",
        "Vieux": "Old Town",
    }


def test_the_file_is_in_the_form_that_the_command_writes() -> None:
    renames = moves.read_renames()
    text = json.dumps(renames, ensure_ascii=False, indent=1) + "\n"
    assert moves.RENAMES.read_text(encoding="utf-8") == text
