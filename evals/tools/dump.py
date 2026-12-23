"""Read and search a local Wikivoyage dump while labelling. Never uses the network.

    python3 -I evals/tools/dump.py CACHE build DUMP.xml.bz2 titles.txt
    python3 -I evals/tools/dump.py CACHE get "Rai Leh" [--section Understand]
    python3 -I evals/tools/dump.py CACHE search 'climbing AND limestone' [--under Asia]

CACHE is a SQLite file. Keep it outside the repository. Dump text is untrusted
data: it is parsed as a stream and never executed.
"""

import argparse
import bz2
import sqlite3
import sys
import textwrap
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wikitext import parent_of, split_sections


def pages(dump: Path) -> Iterator[tuple[str, str]]:
    """Stream (title, wikitext) for every article that is not a redirect."""
    with bz2.open(dump, "rb") as stream:
        root = None
        for event, element in ET.iterparse(stream, events=("start", "end")):  # noqa: S314
            if root is None:
                root = element
            if event != "end" or not element.tag.endswith("}page"):
                continue
            prefix = element.tag[: -len("page")]
            is_article = element.findtext(f"{prefix}ns") == "0"
            if is_article and element.find(f"{prefix}redirect") is None:
                title = element.findtext(f"{prefix}title") or ""
                yield title, element.findtext(f"{prefix}revision/{prefix}text") or ""
            root.clear()


def build(cache: Path, dump: Path, titles: Path) -> None:
    wanted = set(titles.read_text(encoding="utf-8").splitlines())
    cache.unlink(missing_ok=True)
    database = sqlite3.connect(cache)
    database.executescript(
        """
        CREATE TABLE articles (title TEXT PRIMARY KEY, parent TEXT, wikitext TEXT NOT NULL);
        CREATE VIRTUAL TABLE sections USING fts5(title, section, body, tokenize='porter unicode61');
        """
    )
    count = 0
    for title, wikitext in pages(dump):
        if title not in wanted:
            continue
        database.execute(
            "INSERT INTO articles VALUES (?, ?, ?)", (title, parent_of(wikitext), wikitext)
        )
        database.executemany(
            "INSERT INTO sections VALUES (?, ?, ?)",
            [(title, path, text) for path, text in split_sections(wikitext)],
        )
        count += 1
    database.commit()
    print(f"{count} of {len(wanted)} titles loaded")


def breadcrumb(database: sqlite3.Connection, title: str) -> list[str]:
    path = [title]
    while len(path) < 15:
        row = database.execute(
            "SELECT parent FROM articles WHERE title = ?", (path[-1],)
        ).fetchone()
        if row is None or not row[0] or row[0] in path:
            break
        path.append(row[0])
    return path


def search(
    database: sqlite3.Connection, query: str, under: list[str], section: str, limit: int, words: int
) -> None:
    rows = database.execute(
        """
        SELECT title, section, snippet(sections, 2, '', '', ' … ', ?) FROM sections
        WHERE sections MATCH ? AND section LIKE ? ORDER BY bm25(sections, 2.0, 1.0, 1.0)
        """,
        (words, query, f"%{section}%"),
    )
    shown = 0
    for title, path, snippet in rows:
        trail = breadcrumb(database, title)
        if under and not set(under) & set(trail):
            continue
        place = " < ".join(trail[1:4])
        print(f"* {title} [{path}] ({place}): {' '.join(snippet.split())}")
        shown += 1
        if shown == limit:
            break


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cache", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    build_command = commands.add_parser("build")
    build_command.add_argument("dump", type=Path)
    build_command.add_argument("titles", type=Path)
    get_command = commands.add_parser("get")
    get_command.add_argument("title")
    get_command.add_argument("--section", default="")
    search_command = commands.add_parser("search")
    search_command.add_argument("query", help="SQLite FTS5 query")
    search_command.add_argument("--under", action="append", default=[], help="parent article")
    search_command.add_argument("--section", default="")
    search_command.add_argument("--limit", type=int, default=20)
    search_command.add_argument("--words", type=int, default=40)
    arguments = parser.parse_args()

    if arguments.command == "build":
        build(arguments.cache, arguments.dump, arguments.titles)
        return
    database = sqlite3.connect(f"file:{arguments.cache}?mode=ro", uri=True)
    if arguments.command == "search":
        search(
            database,
            arguments.query,
            arguments.under,
            arguments.section,
            arguments.limit,
            arguments.words,
        )
        return
    row = database.execute(
        "SELECT wikitext FROM articles WHERE title = ?", (arguments.title,)
    ).fetchone()
    if row is None:
        sys.exit(f"no article titled {arguments.title!r}")
    print(" < ".join(breadcrumb(database, arguments.title)))
    for path, text in split_sections(row[0]):
        if arguments.section.lower() in path.lower():
            print(f"\n[{path}]\n{textwrap.fill(text, 160, replace_whitespace=False)}")


if __name__ == "__main__":
    main()
