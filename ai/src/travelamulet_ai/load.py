"""Load a Wikivoyage dump into PostgreSQL: python -m travelamulet_ai.load DUMP [--apply]

Without --apply it does all the work except writing, and prints the same report.
"""

import argparse
import os
import sys
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from itertools import batched
from multiprocessing import get_context
from pathlib import Path

import psycopg

from travelamulet_ai.corpus import NO_TIME_LIMIT, Saved, save_articles, save_places
from travelamulet_ai.embedding import load_vocabulary, token_counter
from travelamulet_ai.wikivoyage.article import Article, build_article
from travelamulet_ai.wikivoyage.dump import Page, read_pages
from travelamulet_ai.wikivoyage.places import (
    Location,
    Place,
    locate,
    normalize_title,
    read_place,
    skip_reason,
)
from travelamulet_ai.wikivoyage.split import TokenCounter

ARTICLES_PER_TRANSACTION = 200


@dataclass(slots=True)
class Report:
    pages: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    kinds: Counter[str] = field(default_factory=Counter)
    kept: int = 0
    unknown_parents: int = 0
    with_country: int = 0
    with_coordinates: int = 0
    without_text: int = 0
    passages: int = 0
    words: int = 0
    places_changed: int = 0
    saved: Saved | None = None
    seconds: float = 0

    def lines(self) -> Iterator[str]:
        yield f"pages read            {self.pages:>9,}"
        for reason, count in self.skipped.most_common():
            yield f"  skipped: {reason:<20}{count:>9,}"
        yield f"articles kept         {self.kept:>9,}"
        for kind, count in self.kinds.most_common():
            yield f"  {kind:<20}{count:>9,}"
        yield f"  with a country      {self.with_country:>9,}"
        yield f"  with coordinates    {self.with_coordinates:>9,}"
        yield f"  parent not found    {self.unknown_parents:>9,}"
        yield f"  with no text        {self.without_text:>9,}"
        yield f"passages              {self.passages:>9,}"
        yield f"words                 {self.words:>9,}"
        yield f"words per passage     {self.words / max(self.passages, 1):>9.0f}"
        yield f"seconds               {self.seconds:>9.0f}"
        if self.saved is None:
            yield "dry run: nothing was written. Add --apply to write."
            return
        s = self.saved
        yield f"places changed        {self.places_changed:>9,}"
        yield f"articles added        {s.added:>9,}"
        yield f"articles replaced     {s.replaced:>9,}"
        yield f"articles unchanged    {s.unchanged:>9,}"
        yield f"articles older than the database's {s.older_than_database:,}"
        yield (
            f"passages written {s.passages_written:,}, kept {s.passages_kept:,}, "
            f"deleted {s.passages_deleted:,}"
        )
        if not (self.places_changed or s.added or s.replaced):
            yield "nothing changed: the database already had this dump."


def survey(pages: Iterable[Page], report: Report) -> tuple[dict[str, Place], dict[str, str]]:
    """First pass: which articles exist, and what each says its parent is."""
    places: dict[str, Place] = {}
    redirects: dict[str, str] = {}
    for page in pages:
        report.pages += 1
        if page.namespace == 0 and page.redirect is not None:
            redirects[page.title] = normalize_title(page.redirect.split("#")[0])
        if reason := skip_reason(page):
            report.skipped[reason] += 1
        else:
            places[page.title] = read_place(page)
    return places, redirects


def load(
    dump: Path,
    count_tokens: TokenCounter | None = None,
    connection: psycopg.Connection | None = None,
    titles_out: Path | None = None,
    workers: int = 1,
) -> Report:
    """Read the dump twice: a breadcrumb needs every article's parent before any text is split."""
    started = time.monotonic()
    report = Report()
    places, redirects = survey(read_pages(dump), report)
    locations = locate(places, redirects)

    report.kept = len(places)
    report.kinds.update(place.kind for place in places.values())
    report.with_country = sum(at.country is not None for at in locations.values())
    report.unknown_parents = sum(
        place.parent_title is not None and locations[title].parent_id is None
        for title, place in places.items()
    )
    if titles_out:
        titles_out.write_text("".join(f"{title}\n" for title in sorted(places)), encoding="utf-8")
    if connection:
        report.saved = Saved()
        report.places_changed = save_places(connection, places, locations)

    located = _located(read_pages(dump), locations)
    for articles in batched(_build(located, count_tokens, workers), ARTICLES_PER_TRANSACTION):
        for article in articles:
            report.without_text += not article.passages
            report.with_coordinates += article.latitude is not None
            report.passages += len(article.passages)
            report.words += sum(len(p.passage.text.split()) for p in article.passages)
        if connection and report.saved is not None:
            report.saved += save_articles(connection, articles)
    if connection:
        connection.execute("ANALYZE places, article_versions, passages")

    report.seconds = time.monotonic() - started
    return report


def _located(
    pages: Iterable[Page], locations: Mapping[str, Location]
) -> Iterator[tuple[Page, Location]]:
    for page in pages:
        if page.namespace == 0 and (location := locations.get(page.title)):
            yield page, location


def _build(
    located: Iterator[tuple[Page, Location]], count_tokens: TokenCounter | None, workers: int
) -> Iterator[Article]:
    if workers <= 1:
        count_tokens = count_tokens or token_counter(load_vocabulary())
        for page, location in located:
            yield build_article(page, location, count_tokens)
        return
    # Rounds of a fixed size: Pool.imap alone would read the whole dump ahead of slow writes.
    with get_context("spawn").Pool(workers, _start_worker, (load_vocabulary(),)) as pool:
        for chunk in batched(located, workers * 100):
            yield from pool.map(_build_in_worker, chunk, chunksize=10)


_worker_counter: TokenCounter | None = None


def _start_worker(vocabulary: str) -> None:
    global _worker_counter
    _worker_counter = token_counter(vocabulary)


def _build_in_worker(item: tuple[Page, Location]) -> Article:
    if _worker_counter is None:
        raise RuntimeError("the worker was not started")
    return build_article(*item, _worker_counter)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m travelamulet_ai.load", description=__doc__)
    parser.add_argument("dump", type=Path, help="pages-articles.xml.bz2")
    parser.add_argument("--apply", action="store_true", help="write to DATABASE_URL")
    parser.add_argument("--titles-out", type=Path, help="write every kept title, one per line")
    parser.add_argument("--workers", type=int, default=max((os.cpu_count() or 2) - 2, 1))
    options = parser.parse_args()

    if not options.apply:
        report = load(options.dump, titles_out=options.titles_out, workers=options.workers)
    else:
        url = os.environ.get("DATABASE_URL")
        if not url:
            parser.error("--apply needs DATABASE_URL")
        with psycopg.connect(url, autocommit=True, options=NO_TIME_LIMIT) as connection:
            report = load(
                options.dump,
                connection=connection,
                titles_out=options.titles_out,
                workers=options.workers,
            )
    sys.stdout.writelines(f"{line}\n" for line in report.lines())


if __name__ == "__main__":
    main()
