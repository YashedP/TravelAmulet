"""Load the sample as the real commands do, and pretend that each article was edited once.

The pretended revision is far above every message of the experiment. So the pipeline already has
the newest text, stores each edit, and never asks Wikivoyage.
"""

import os
import sys
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector
from travelamulet_ai.embedding import DEFAULT_MODEL, MODELS, OnnxEmbedder, token_counter
from travelamulet_ai.index_versions import activate, create_version, embed_missing, finish_build
from travelamulet_ai.load import load
from travelamulet_ai.models import folder_of
from travelamulet_ai.wikivoyage.dump import read_pages

NEWEST = 10**15


def main() -> None:
    dump = Path(sys.argv[1])
    folder = folder_of(os.environ["MODELS_DIR"], DEFAULT_MODEL)
    if folder is None:
        raise SystemExit("MODELS_DIR is not set")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as connection:
        register_vector(connection)
        count_tokens = token_counter((folder / "tokenizer.json").read_text())
        report = load(dump, count_tokens, connection)
        version = create_version(connection, MODELS[DEFAULT_MODEL])
        embed_missing(connection, version, OnnxEmbedder(MODELS[DEFAULT_MODEL], path=folder))
        finish_build(connection, version, "64MB")
        activate(connection, version.id)
        kept = {row[0] for row in connection.execute("SELECT page_id FROM places")}
        for page in read_pages(dump):
            if page.page_id in kept:
                connection.execute(
                    """INSERT INTO article_sources (page_id, title, namespace, model, revision_id,
                           revised_at, wikitext, deleted, fetched_at)
                       VALUES (%s, %s, 0, %s, %s, %s, %s, false, clock_timestamp())""",
                    (page.page_id, page.title, page.model, NEWEST, page.revised_at, page.text),
                )
    sys.stdout.write(f"{len(kept)} articles, {report.passages} passages\n")


if __name__ == "__main__":
    main()
