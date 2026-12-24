import hashlib
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path

import numpy as np
import psycopg
import pytest
from conftest import count_tokens

from travelamulet_ai import index_versions as iv
from travelamulet_ai.embed import pick_version
from travelamulet_ai.embedding import DEFAULT_MODEL, MODELS, Model, OnnxEmbedder, embed_query
from travelamulet_ai.load import load

SMALL = Model("fake-small", 8, "Question: ")
LARGE = Model("fake-large", 16)


class FakeEmbedder:
    """A vector decided by the text's hash."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self.seen: list[str] = []

    def embed(self, texts: Sequence[str]) -> Iterator[np.ndarray]:
        for text in texts:
            self.seen.append(text)
            seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8])
            vector = np.random.default_rng(seed).normal(size=self.model.dimensions)
            yield (vector / np.linalg.norm(vector)).astype(np.float32)


@pytest.fixture
def corpus(database: psycopg.Connection, dump: Path) -> psycopg.Connection:
    load(dump, count_tokens, database)
    return database


def build(connection: psycopg.Connection, model: Model) -> iv.IndexVersion:
    version = iv.create_version(connection, model)
    iv.embed_missing(connection, version, FakeEmbedder(model))
    iv.finish_build(connection, version, "32MB")
    return iv.get_version(connection, version.id)


def statuses(connection: psycopg.Connection) -> list[str]:
    return [version.status for version in iv.list_versions(connection)]


def test_an_interrupted_build_continues(
    corpus: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(iv, "PASSAGES_PER_TRANSACTION", 7)
    version = iv.create_version(corpus, SMALL)
    total = iv.count_missing(corpus, version)

    embedder = FakeEmbedder(SMALL)
    assert iv.embed_missing(corpus, version, embedder, limit=10) == 10
    with pytest.raises(iv.IndexVersionError, match="lacks"):
        iv.finish_build(corpus, version)
    assert statuses(corpus) == ["building"]

    assert iv.embed_missing(corpus, version, embedder) == total - 10
    assert len(set(embedder.seen)) == total
    assert any(text.startswith("Bauchi\nEat\n- ") for text in embedder.seen)
    iv.finish_build(corpus, version)
    assert statuses(corpus) == ["ready"]
    assert iv.embed_missing(corpus, version, FakeEmbedder(SMALL)) == 0


def test_the_index_finds_a_passage_by_its_vector(corpus: psycopg.Connection) -> None:
    version = build(corpus, SMALL)
    embedder = FakeEmbedder(SMALL)
    row = corpus.execute("SELECT id, breadcrumb, section_path, text FROM passages LIMIT 1")
    passage_id, *parts = row.fetchone()
    vector = next(embedder.embed([iv.embedding_text(*parts)]))

    query = f"SELECT passage_id FROM passage_vectors_{version.id} ORDER BY embedding <=> %s LIMIT 1"
    with corpus.transaction():
        corpus.execute("SET LOCAL enable_seqscan = off")
        plan = str(corpus.execute(f"EXPLAIN {query}", (iv.HalfVector(vector),)).fetchall())
        found = corpus.execute(query, (iv.HalfVector(vector),)).fetchone()

    assert f"passage_vectors_{version.id}_hnsw" in plan
    assert found == (passage_id,)


def test_switching_models_and_back(corpus: psycopg.Connection) -> None:
    small, large = build(corpus, SMALL), build(corpus, LARGE)
    assert iv.active_version(corpus) is None

    iv.activate(corpus, small.id)
    iv.activate(corpus, small.id)
    iv.activate(corpus, large.id)
    assert statuses(corpus) == ["retired", "active"]
    assert iv.active_version(corpus).model == "fake-large"

    # A retired version may have missed updates, so it has to be completed first.
    with pytest.raises(iv.IndexVersionError, match="retired"):
        iv.activate(corpus, small.id)
    iv.finish_build(corpus, small)
    iv.activate(corpus, small.id)
    assert statuses(corpus) == ["active", "retired"]

    with pytest.raises(iv.IndexVersionError, match="is active"):
        iv.drop_version(corpus, small.id)
    iv.drop_version(corpus, large.id)
    assert statuses(corpus) == ["active"]


def test_a_version_that_is_kept_can_come_back_at_once(corpus: psycopg.Connection) -> None:
    small, large = build(corpus, SMALL), build(corpus, LARGE)
    iv.activate(corpus, small.id)
    iv.activate(corpus, large.id, keep_old=True)
    assert statuses(corpus) == ["ready", "active"]
    iv.activate(corpus, small.id, keep_old=True)
    assert statuses(corpus) == ["active", "ready"]

    with pytest.raises(iv.IndexVersionError, match="is active"):
        iv.retire(corpus, small.id)
    iv.retire(corpus, large.id)
    assert statuses(corpus) == ["active", "retired"]


def test_a_build_that_broke_off_starts_its_index_again(corpus: psycopg.Connection) -> None:
    version = iv.create_version(corpus, SMALL)
    iv.embed_missing(corpus, version, FakeEmbedder(SMALL))
    name = f"passage_vectors_{version.id}_hnsw"
    corpus.execute(
        f"CREATE INDEX {name} ON passage_vectors_{version.id} USING hnsw "
        "(embedding halfvec_cosine_ops)"
    )
    corpus.execute(
        "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(%s)", (name,)
    )
    iv.finish_build(corpus, version, "32MB")
    row = corpus.execute(
        """SELECT indisvalid, reloptions FROM pg_index JOIN pg_class ON oid = indexrelid
           WHERE indexrelid = to_regclass(%s)""",
        (name,),
    ).fetchone()
    assert row == (True, ["m=16", "ef_construction=128"])


def test_an_incomplete_version_cannot_be_activated(corpus: psycopg.Connection) -> None:
    version = build(corpus, SMALL)
    corpus.execute(
        f"DELETE FROM passage_vectors_{version.id} "
        "WHERE passage_id = (SELECT id FROM passages LIMIT 1)"
    )
    with pytest.raises(iv.IndexVersionError, match="lacks 1 "):
        iv.activate(corpus, version.id)
    with pytest.raises(iv.IndexVersionError, match="building"):
        iv.activate(corpus, iv.create_version(corpus, LARGE).id)


def test_the_schema_keeps_exactly_one_active(corpus: psycopg.Connection) -> None:
    small, large = build(corpus, SMALL), build(corpus, LARGE)
    iv.activate(corpus, small.id)

    with pytest.raises(psycopg.errors.UniqueViolation):
        corpus.execute("UPDATE index_versions SET status = 'active' WHERE id = %s", (large.id,))
    with pytest.raises(psycopg.errors.CheckViolation, match="must stay active"):
        corpus.execute("UPDATE index_versions SET status = 'retired' WHERE id = %s", (small.id,))
    with pytest.raises(psycopg.errors.CheckViolation, match="must stay active"):
        corpus.execute("DELETE FROM index_versions WHERE id = %s", (small.id,))
    assert statuses(corpus) == ["active", "ready"]


def test_a_changed_article_loses_only_its_changed_vectors(
    corpus: psycopg.Connection, dump: Path, tmp_path: Path
) -> None:
    version = build(corpus, SMALL)
    edited = tmp_path / "pages.xml"
    edited.write_text(dump.read_text().replace("It is named after Sir", "It honours Sir", 1))
    report = load(edited, count_tokens, corpus)

    assert (report.saved.replaced, report.saved.passages_written) == (1, 1)
    assert iv.count_missing(corpus, version) == 1


def test_a_build_continues_the_models_newest_version(database: psycopg.Connection) -> None:
    first = pick_version(database, DEFAULT_MODEL)

    assert pick_version(database, DEFAULT_MODEL) == first
    assert pick_version(database, DEFAULT_MODEL, new=True).id > first.id


def test_vectors_of_another_model_are_refused(database: psycopg.Connection) -> None:
    version = iv.create_version(database, SMALL)
    with pytest.raises(iv.IndexVersionError, match="fake-small"):
        iv.embed_missing(database, version, FakeEmbedder(replace(SMALL, name="other")))


def test_a_question_gets_the_models_instruction() -> None:
    embedder = FakeEmbedder(SMALL)
    embed_query(embedder, "warm in May?")

    assert embedder.seen == ["Question: warm in May?"]


@pytest.mark.real_model
@pytest.mark.parametrize("coreml", [False, True])
def test_the_bulk_path_agrees_with_the_serving_path(coreml: bool) -> None:
    serving = OnnxEmbedder(MODELS[DEFAULT_MODEL])
    bulk = OnnxEmbedder(MODELS[DEFAULT_MODEL], coreml=coreml)
    texts = [
        f"Greece > Kalymnos\nDo\n{'Limestone routes for climbers. ' * n}" for n in range(1, 60)
    ]

    # One at a time, as the service embeds, against padded batches.
    for text, vector in zip(texts, bulk.embed(texts), strict=True):
        assert float(next(serving.embed([text])) @ vector) > 0.999
