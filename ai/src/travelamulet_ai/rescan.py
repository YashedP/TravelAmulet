"""Flag the stored passages again, after a change to the scanner or to the patterns of stubs.

export DATABASE_URL=postgres://...
uv run python -I -m travelamulet_ai.rescan            # counts, and shows what it found
uv run python -I -m travelamulet_ai.rescan --apply    # writes passage_flags
"""

import argparse
import os
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from uuid import UUID

import psycopg

from travelamulet_ai.corpus import NO_TIME_LIMIT, save_flags
from travelamulet_ai.wikivoyage.article import flags_of


def find(connection: psycopg.Connection) -> Iterator[tuple[UUID, str, tuple[str, ...]]]:
    """Every passage that search has to leave out: id, article title, and reasons."""
    # A named cursor reads in pieces, so the passages do not have to fit in memory.
    with connection.transaction(), connection.cursor("rescan") as cursor:
        cursor.itersize = 5000
        cursor.execute("SELECT id, title, text FROM passages")
        for id_, title, text in cursor:
            if reasons := flags_of(text):
                yield id_, title, reasons


def replace_flags(
    connection: psycopg.Connection, found: Sequence[tuple[UUID, str, tuple[str, ...]]]
) -> None:
    """Make `passage_flags` say what this scan found, and nothing else."""
    with connection.transaction(), connection.cursor() as cursor:
        ids = [id_ for id_, _, _ in found]
        cursor.execute("DELETE FROM passage_flags WHERE NOT passage_id = ANY(%s)", (ids,))
        save_flags(cursor, [(id_, reasons) for id_, _, reasons in found])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="replace the flags in DATABASE_URL")
    options = parser.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        parser.error("DATABASE_URL is not set")
    with psycopg.connect(url, autocommit=True, options=NO_TIME_LIMIT) as connection:
        found = list(find(connection))
        if options.apply:
            replace_flags(connection, found)
    counts = Counter(reason for _, _, reasons in found for reason in reasons)
    for _, title, reasons in found:
        sys.stdout.write(f"{title}: {', '.join(reasons)}\n")
    sys.stdout.write(f"{len(found)} passages, {dict(counts)}\n")
    if not options.apply:
        sys.stdout.write("dry run: nothing was written. Add --apply to write.\n")


if __name__ == "__main__":
    main()
