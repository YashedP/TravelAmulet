"""Search over a small made-up world: Coastland has Reef Town and Dry Town, Hill Country has
Snow Village, and one travel topic belongs to no country."""

import asyncio
import hashlib
import json
import socket
import time
from collections.abc import Awaitable, Callable, Collection, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from psycopg import conninfo
from psycopg_pool import AsyncConnectionPool

from travelamulet_ai import index_versions as iv
from travelamulet_ai.app import create_app
from travelamulet_ai.embedding import DEFAULT_MODEL, Model
from travelamulet_ai.search.engine import Budget, Query, Result, SearchEngine, Version
from travelamulet_ai.search.filters import Filters, UnknownRegionError, allowed_places
from travelamulet_ai.search.ranking import ScoredPassage, fuse, group_by_place
from travelamulet_ai.search.words import (
    Statistics,
    _candidates,
    read_statistics,
    search_words,
)
from travelamulet_ai.settings import Settings
from travelamulet_ai.telemetry import Telemetry

VOCABULARY = ("reef", "snorkel", "dive", "coral", "snow", "ski", "desert", "camel")
REAL_CONNECT = socket.socket.connect

# title, kind, status template, parent, passages as (section, text)
WORLD = [
    ("Coastland", "country", "usablecountry", None, [("", "A long coast with a coral reef.")]),
    ("Hill Country", "country", "usablecountry", None, [("", "Mountains and snow.")]),
    (
        "Reef Town",
        "city",
        "usablecity",
        "Coastland",
        [("Do", "Snorkel on the coral reef, or dive."), ("Eat", "Fish by the reef.")],
    ),
    ("Dry Town", "city", "usablecity", "Coastland", [("Do", "Ride a camel in the desert.")]),
    ("Snow Village", "city", "usablecity", "Hill Country", [("Do", "Ski in deep snow.")]),
    ("Snorkelling", "topic", "usabletopic", None, [("", "Snorkel over a reef. Coral, snorkel.")]),
    ("Diving in Reef Bay", "other", "usablediveguide", "Coastland", [("", "Dive the coral.")]),
    ("Coastish phrasebook", "other", "usablephrasebook", "Coastland", [("", "Reef: riffo.")]),
]


class WordCounter:
    """Counts the words above, so texts about the same thing have similar vectors."""

    model = Model(DEFAULT_MODEL, len(VOCABULARY) + 1)

    def embed(self, texts: Sequence[str]) -> Iterator[np.ndarray]:
        for text in texts:
            counts = [text.lower().count(word) for word in VOCABULARY]
            vector = np.array([*counts, 0.1], dtype=np.float32)
            yield vector / np.linalg.norm(vector)


class OppositeCounter(WordCounter):
    """Another model: its vectors have as many numbers, and mean something else."""

    model = Model("opposite", len(VOCABULARY) + 1)

    def embed(self, texts: Sequence[str]) -> Iterator[np.ndarray]:
        for vector in super().embed(texts):
            yield -vector[::-1]


class Shelf:
    """The models of this machine, by name."""

    def __init__(self, *embedders: WordCounter) -> None:
        self.embedders = {embedder.model.name: embedder for embedder in embedders}
        self.kept: set[str] = set()

    def find(self, name: str) -> WordCounter | None:
        return self.embedders.get(name)

    def keep(self, names: Collection[str]) -> None:
        self.kept = set(names)


class PrefersDeserts:
    """A re-ranker whose opinion differs from both searches."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def score(self, _: str, texts: Sequence[str]) -> list[float]:
        self.seen += texts
        return [0.9 if "desert" in text else 0.1 for text in texts]


@pytest.fixture
def world(database: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> psycopg.Connection:
    # In eight articles every word is common, so each one has to be enough alone.
    monkeypatch.setattr("travelamulet_ai.search.words.RARE_WORD", 1)
    monkeypatch.setattr("travelamulet_ai.search.words.MOST_CANDIDATES", len(WORLD))
    ids = {title: f"wv-{number}" for number, (title, *_) in enumerate(WORLD)}
    for number, (title, kind, template, parent, passages) in enumerate(WORLD):
        place = ids[title]
        breadcrumb = f"{parent} > {title}" if parent else title
        database.execute(
            """INSERT INTO places (id, page_id, title, url, kind, status_template, parent_id,
                                   country, breadcrumb)
               VALUES (%s, %s, %s, 'https://example.com', %s, %s, %s, %s, %s)""",
            (place, number, title, kind, template, ids.get(parent), parent, breadcrumb),
        )
        database.execute("INSERT INTO article_versions VALUES (%s, 1, now(), now(), '')", (place,))
        for ordinal, (section, text) in enumerate(passages):
            passage = hashlib.md5(f"{title}{ordinal}".encode(), usedforsecurity=False).hexdigest()
            database.execute(
                """INSERT INTO passages (id, place_id, revision_id, ordinal, title, breadcrumb,
                                         section_path, text, token_count, content_hash)
                   VALUES (%s, %s, 1, %s, %s, %s, %s, %s, 10, '')""",
                (passage, place, ordinal, title, breadcrumb, section, text),
            )
    database.execute("ANALYZE passages")
    return database


@pytest.fixture
def indexed(world: psycopg.Connection) -> psycopg.Connection:
    embedder = WordCounter()
    version = iv.create_version(world, embedder.model)
    iv.embed_missing(world, version, embedder)
    iv.finish_build(world, version, "32MB")
    iv.activate(world, version.id)
    return world


@pytest.fixture
def local_network(monkeypatch: pytest.MonkeyPatch, isolated: None) -> None:  # noqa: ARG001
    """The event loop opens sockets to itself, which conftest refuses."""
    monkeypatch.setattr(socket.socket, "connect", REAL_CONNECT)


def dsn(connection: psycopg.Connection) -> str:
    """The test database, in the schema of this test."""
    schema = connection.execute("SELECT current_schema()").fetchone()
    assert schema
    return conninfo.make_conninfo(
        connection.info.dsn,
        password=connection.info.password,
        options=f"-c search_path={schema[0]},public",
    )


def ask[T](
    connection: psycopg.Connection, use: Callable[[psycopg.AsyncConnection], Awaitable[T]]
) -> T:
    async def run() -> T:
        async with await psycopg.AsyncConnection.connect(dsn(connection)) as asynchronous:
            return await use(asynchronous)

    return asyncio.run(run())


def titles_of(connection: psycopg.Connection, ids: Sequence[str]) -> list[str]:
    known = dict(connection.execute("SELECT id, title FROM places").fetchall())
    return [known[id_] for id_ in ids]


def inside(connection: psycopg.Connection, filters: Filters) -> set[str]:
    ids = ask(connection, lambda c: allowed_places(c, filters))
    assert ids is not None
    return set(titles_of(connection, ids))


def by_words(
    connection: psycopg.Connection, question: str, filters: Filters | None = None
) -> list[str]:
    filters = filters or Filters()

    async def use(c: psycopg.AsyncConnection) -> list[tuple[str, str, float]]:
        allowed = await allowed_places(c, filters)
        return await search_words(c, question, await read_statistics(c), filters, allowed, 10)

    rows = ask(connection, use)
    assert [row[2] for row in rows] == sorted((row[2] for row in rows), reverse=True)
    return list(dict.fromkeys(titles_of(connection, [row[1] for row in rows])))


def test_a_passage_in_both_lists_beats_one_that_leads_a_single_list() -> None:
    a, b, c = (ScoredPassage(name, "place", 1) for name in "abc")
    merged = fuse([[a, b], [c, b]])
    assert [passage.id for passage in merged] == ["b", "a", "c"]
    assert merged[0].score == pytest.approx(2 / 62)


def test_a_place_takes_the_score_of_its_best_passage() -> None:
    passages = [ScoredPassage("1", "x", 0.9), ScoredPassage("2", "y", 0.8)]
    passages += [ScoredPassage("3", "y", 0.7)]
    places = group_by_place(passages)
    assert [(place.id, place.score, len(place.passages)) for place in places] == [
        ("x", 0.9, 1),
        ("y", 0.8, 2),
    ]


def test_rare_words_and_unusual_pairs_choose_the_candidates() -> None:
    share = {"shoebill": 0.0005, "snorkel": 0.0012, "calm": 0.01, "beach": 0.2, "town": 0.5}
    assert _candidates(share) == "'shoebill' | ('snorkel' & 'calm') | ('snorkel' & 'beach')"
    # Neither word is unusual, and nor are both together. Together they are still rarer than alone.
    assert _candidates({"beach": 0.2, "town": 0.5}) == "('beach' & 'town')"
    assert _candidates({"beach": 0.2}) == "'beach'"


def test_a_question_reads_a_limited_number_of_candidates() -> None:
    # Each pair alone is expected in 0.4% of the passages, and there are fifteen.
    share = dict.fromkeys(("bus", "train", "car", "rain", "old", "easi"), 0.063)
    assert _candidates(share).count("&") == 2
    # Many rare pairs, as in a question of 400 characters.
    share = {f"word{number}": 0.016 for number in range(30)}
    assert _candidates(share).count("&") == 39


def test_a_word_outside_the_statistics_counts_as_rare() -> None:
    statistics = Statistics({"beach": 0.2, "museum": 0.02})
    assert statistics.share("beach") == 0.2
    assert statistics.share("shoebill") == 0.01
    assert 0 < Statistics({}).share("anything") < 1


def test_a_region_holds_everything_below_it(world: psycopg.Connection) -> None:
    coast = {
        "Coastland",
        "Reef Town",
        "Dry Town",
        "Diving in Reef Bay",
        "Coastish phrasebook",
    }
    assert inside(world, Filters(region_in=["Coastland"])) == coast
    assert inside(world, Filters(["Coastland"], ["Reef Town"])) == coast - {"Reef Town"}
    assert "Snow Village" in inside(world, Filters(region_not_in=["Coastland"]))
    assert ask(world, lambda c: allowed_places(c, Filters())) is None


def test_an_unknown_region_is_an_error(world: psycopg.Connection) -> None:
    with pytest.raises(UnknownRegionError, match="Atlantis"):
        inside(world, Filters(region_in=["Coastland", "Atlantis"]))


def test_words_find_a_place_although_no_passage_has_every_word(world: psycopg.Connection) -> None:
    question = "I would really love to snorkel somewhere with a healthy coral reef"
    found = by_words(world, question)
    assert found[0] == "Reef Town"
    # Topics and phrasebooks are not places. A dive guide is.
    assert "Snorkelling" not in found
    assert "Coastish phrasebook" not in found
    assert "Diving in Reef Bay" in found


def test_words_respect_the_limits(world: psycopg.Connection) -> None:
    only_topics = Filters(kinds=("topic",))
    assert by_words(world, "snorkel reef", only_topics) == ["Snorkelling"]
    hills = by_words(world, "snow reef", Filters(region_in=["Hill Country"]))
    assert sorted(hills) == ["Hill Country", "Snow Village"]


@pytest.mark.parametrize(
    "question",
    [
        "the and of",
        "?!",
        " ".join(f"word{n}" for n in range(60)),
        "' | \\ & !( :*",
        "it's a \\'reef",
    ],
)
def test_words_survive_odd_questions(world: psycopg.Connection, question: str) -> None:
    by_words(world, question)


@pytest.fixture
def service(indexed: psycopg.Connection, local_network: None) -> Iterator["Service"]:  # noqa: ARG001
    with Service(indexed) as running:
        yield running


class Service:
    """The whole application on the test database, with stand-in models."""

    def __init__(self, connection: psycopg.Connection, **settings: object) -> None:
        self.spans = InMemorySpanExporter()
        self.metrics = InMemoryMetricReader()
        self.reranker = PrefersDeserts()
        self.models = Shelf(WordCounter(), OppositeCounter())
        tracer_provider = TracerProvider()
        tracer_provider.add_span_processor(SimpleSpanProcessor(self.spans))
        app = create_app(
            settings_for(connection, settings),
            Telemetry(tracer_provider, MeterProvider(metric_readers=[self.metrics])),
            lambda _: (self.models, self.reranker),
        )
        self.client = TestClient(app)

    def __enter__(self) -> "Service":
        self.client.__enter__()
        return self

    def __exit__(self, *error: object) -> None:
        self.client.__exit__(*error)

    def search(self, **body: object) -> dict:
        response = self.client.post("/v1/search", json=body)
        assert response.status_code == 200, response.text
        return response.json()


def settings_for(connection: psycopg.Connection, settings: dict[str, object]) -> Settings:
    return Settings(**{"database_url": dsn(connection), **settings})


@pytest.mark.parametrize("version", ["words", "vectors", "hybrid"])
def test_every_version_finds_the_reef(service: Service, version: str) -> None:
    answer = service.search(query="snorkel on a coral reef", version=version, limit=2)
    assert answer["version"] == version
    assert len(answer["places"]) == 2
    best = answer["places"][0]
    assert (best["title"], best["kind"], best["country"]) == ("Reef Town", "city", "Coastland")
    assert best["passages"][0]["section_path"] == "Do"
    assert "Snorkel" in best["passages"][0]["text"]
    assert (answer["index"] is None) == (version == "words")


def test_the_reranker_has_the_last_word(service: Service) -> None:
    query = "reef, snow, or a camel ride"
    answer = service.search(query=query, version="hybrid_rerank", rerank=20)
    assert answer["places"][0]["title"] == "Dry Town"
    assert answer["places"][0]["score"] == 0.9
    # It reads where a passage is from, as the embedding model does.
    assert any(text.startswith("Coastland > Dry Town\nDo\n") for text in service.reranker.seen)


def test_only_the_asked_number_is_reranked(service: Service) -> None:
    query = "a coral reef, a camel in the desert, or deep snow"
    places = service.search(query=query, rerank=2)["places"]
    assert len(service.reranker.seen) == 2
    # The rest still comes back, behind what the re-ranker read.
    assert len(places) > 2
    assert places[-1]["score"] == 0


@pytest.mark.parametrize("version", ["words", "vectors", "hybrid", "hybrid_rerank"])
def test_limits_hold_in_every_version(service: Service, version: str) -> None:
    filters = {"region_in": ["Coastland"], "region_not_in": ["Reef Town"], "kinds": ["city"]}
    answer = service.search(query="coral reef in the desert", version=version, filters=filters)
    assert [place["title"] for place in answer["places"]] == ["Dry Town"]


def test_the_two_ways_to_limit_vectors_agree(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {
        "query": "coral reef",
        "version": "vectors",
        "filters": {"region_in": ["Coastland"]},
    }
    scanned = service.search(**body)["places"]
    monkeypatch.setattr("travelamulet_ai.search.vectors.SCAN_PLACES", 0)
    walked = service.search(**body)["places"]
    assert [p["title"] for p in scanned] == [p["title"] for p in walked]
    assert [p["score"] for p in scanned] == pytest.approx([p["score"] for p in walked])


def test_stages_are_spans_and_metrics(service: Service) -> None:
    answer = service.search(query="coral reef")
    stages = {"limits", "words", "embed", "vectors", "merge", "rerank", "load"}
    assert set(answer["stage_seconds"]) == stages

    spans = {span.name: span for span in service.spans.get_finished_spans()}
    whole = spans["search"]
    assert whole.parent.span_id == spans["POST /v1/search"].context.span_id
    for stage in stages:
        assert spans[f"search {stage}"].parent.span_id == whole.context.span_id
        assert spans[f"search {stage}"].attributes["search.stage.duration"] > 0
        assert whole.attributes[f"search.{stage}.duration"] > 0
    assert whole.attributes["search.index.id"] == answer["index"]["id"]
    assert whole.attributes["search.index.model"] == DEFAULT_MODEL
    # The question can hold personal details, so it is in no span.
    assert "coral" not in str([dict(span.attributes) for span in spans.values()])

    points = {
        metric.name: metric.data.data_points
        for resource in service.metrics.get_metrics_data().resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }
    assert dict(points["travelamulet.search.duration"][0].attributes) == {
        "search.version": "hybrid_rerank"
    }
    measured = {
        point.attributes["search.stage"] for point in points["travelamulet.search.stage.duration"]
    }
    assert measured == stages


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"query": "  "},
        {"query": "x" * 501},
        {"query": "reef", "version": "magic"},
        {"query": "reef", "limit": 0},
        {"query": "reef", "rerank": 1000},
        {"query": "reef", "filters": {"country": "Coastland"}},
        {"query": "reef", "filters": {"kinds": ["planet"]}},
    ],
)
def test_a_wrong_request_is_refused(service: Service, body: dict) -> None:
    assert service.client.post("/v1/search", json=body).status_code == 422


def test_an_unknown_region_is_named(service: Service) -> None:
    response = service.client.post(
        "/v1/search", json={"query": "reef", "filters": {"region_in": ["Atlantis"]}}
    )
    assert response.status_code == 422
    assert response.json()["unknown_regions"] == ["Atlantis"]


def test_a_slow_search_is_given_up(indexed: psycopg.Connection, local_network: None) -> None:  # noqa: ARG001
    with Service(indexed, search_timeout_seconds=0.001) as service:
        response = service.client.post("/v1/search", json={"query": "reef"})
    assert response.status_code == 504


def test_ready_needs_an_active_index(world: psycopg.Connection, local_network: None) -> None:  # noqa: ARG001
    with Service(world) as service:
        assert service.client.get("/healthz").status_code == 200
        assert service.client.get("/readyz").status_code == 503
        assert service.client.post("/v1/search", json={"query": "reef"}).status_code == 503
        # Word search needs no index.
        assert service.search(query="reef", version="words")["places"]

        embedder = WordCounter()
        version = iv.create_version(world, embedder.model)
        iv.embed_missing(world, version, embedder)
        iv.finish_build(world, version, "32MB")
        iv.activate(world, version.id)
        assert service.client.get("/readyz").status_code == 200


def second_index(connection: psycopg.Connection) -> iv.IndexVersion:
    embedder = OppositeCounter()
    version = iv.create_version(connection, embedder.model)
    iv.embed_missing(connection, version, embedder)
    iv.finish_build(connection, version, "32MB")
    return version


def test_a_ready_version_can_be_compared_before_it_is_active(
    indexed: psycopg.Connection, service: Service
) -> None:
    active = service.search(query="coral reef", version="vectors")
    building = iv.create_version(indexed, OppositeCounter.model)
    refused = service.client.post("/v1/search", json={"query": "reef", "index": building.id})
    assert refused.status_code == 422

    second = second_index(indexed)
    compared = service.search(query="coral reef", version="vectors", index=second.id)
    assert compared["index"] == {"id": second.id, "model": "opposite"}
    # The question went through the model of that version, so the best score is still a perfect one.
    assert compared["places"][0]["score"] == pytest.approx(active["places"][0]["score"], abs=1e-3)
    assert service.search(query="coral reef", version="vectors")["index"] == active["index"]


def test_every_search_during_switches_is_whole(
    indexed: psycopg.Connection, service: Service
) -> None:
    first = iv.active_version(indexed)
    second = second_index(indexed)
    expected = {
        version.id: service.search(query="coral reef", version="vectors", index=version.id)
        for version in (first, second)
    }
    served = []
    with ThreadPoolExecutor(4) as pool:
        searches = [
            pool.submit(service.search, query="coral reef", version="vectors") for _ in range(80)
        ]
        for turn in range(10):
            target = second if turn % 2 == 0 else first
            iv.activate(indexed, target.id, keep_old=True)
        for search in searches:
            answer = search.result()
            served.append(answer["index"]["id"])
            assert answer["places"] == expected[answer["index"]["id"]]["places"]
    assert set(served) <= {first.id, second.id}
    assert service.search(query="coral reef", version="vectors")["index"]["id"] == first.id


def test_ready_needs_the_model_of_the_active_index(
    indexed: psycopg.Connection,
    local_network: None,  # noqa: ARG001
) -> None:
    other = replace(WordCounter.model, name="another-model")
    version = iv.create_version(indexed, other)
    embedder = WordCounter()
    embedder.model = other
    iv.embed_missing(indexed, version, embedder)
    iv.finish_build(indexed, version, "32MB")
    iv.activate(indexed, version.id)
    with Service(indexed) as service:
        assert service.client.get("/readyz").status_code == 503


def test_without_a_database_only_search_is_off(local_network: None) -> None:  # noqa: ARG001
    providers = Telemetry(TracerProvider(), MeterProvider())
    with TestClient(create_app(Settings(), providers)) as client:
        assert client.get("/readyz").status_code == 200
        assert client.post("/v1/search", json={"query": "reef"}).status_code == 503


def test_the_database_password_is_not_printed() -> None:
    assert "secret" not in repr(Settings(database_url="postgres://app:secret@db/app"))


@pytest.mark.parametrize("version", ["words", "vectors", "hybrid", "hybrid_rerank"])
def test_a_flagged_passage_is_not_found(
    indexed: psycopg.Connection, service: Service, version: str
) -> None:
    indexed.execute(
        """INSERT INTO passage_flags
           SELECT id, '{override}', 1, now() FROM passages WHERE text LIKE 'Snorkel on%'"""
    )
    answer = service.search(query="snorkel on a coral reef", version=version)
    texts = [p["text"] for place in answer["places"] for p in place["passages"]]
    assert texts
    assert not any(text.startswith("Snorkel on") for text in texts)


def test_a_crowded_reranker_is_skipped_when_asked(
    indexed: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = SearchEngine._rerank_now

    async def run() -> None:
        ran: list[bool] = []
        others_are_done = asyncio.Event()

        async def held(*args: object) -> object:
            ran.append(True)
            await others_are_done.wait()
            return await original(*args)  # type: ignore[arg-type]

        monkeypatch.setattr(SearchEngine, "_rerank_now", held)
        metrics = InMemoryMetricReader()
        async with AsyncConnectionPool(dsn(indexed), max_size=8, open=False) as pool:
            engine = SearchEngine(
                pool,
                Shelf(WordCounter()),
                PrefersDeserts(),
                TracerProvider(),
                MeterProvider(metric_readers=[metrics]),
            )
            query = Query("coral reef", budget=Budget(lists=60, rerank=60))
            searches = [asyncio.create_task(engine.search(query)) for _ in range(6)]
            # Two hold the re-ranker, so only the four that skip it can end.
            for finished in range(4):
                done, _ = await asyncio.wait(searches, return_when=asyncio.FIRST_COMPLETED)
                searches = [search for search in searches if search not in done]
                if len(searches) == 2:
                    break
                assert finished < 4
            assert len(ran) == len(searches) == 2
            others_are_done.set()
            assert all(result.places for result in await asyncio.gather(*searches))
            await engine.search(Query("coral reef", version=Version.WORDS))
        counted = {
            (point.attributes["search.reranked"], point.attributes["search.rerank.skip_reason"]): (
                point.value
            )
            for resource in metrics.get_metrics_data().resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
            if metric.name == "travelamulet.search.reranks"
            for point in metric.data.data_points
        }
        assert counted == {(True, ""): 2, (False, "busy"): 4}

    asyncio.run(run())


async def stuck(*_: object) -> list[tuple[str, str, float]]:
    await asyncio.sleep(60)
    return []


async def broken(*_: object) -> list[tuple[str, str, float]]:
    raise psycopg.errors.OutOfMemory("a query wanted too much")


async def empty(*_: object) -> list[tuple[str, str, float]]:
    return []


async def stopped(*_: object) -> list[tuple[str, str, float]]:
    raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")


class SlowToRank(PrefersDeserts):
    """It cannot be stopped, like the real one."""

    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.seconds = seconds

    def score(self, question: str, texts: Sequence[str]) -> list[float]:
        time.sleep(self.seconds)
        return super().score(question, texts)


def search_with(
    connection: psycopg.Connection, query: Query, reranker: PrefersDeserts | None = None
) -> tuple[Result, dict[tuple[str, str], int]]:
    """One search, and what the metric says was left out."""
    metrics = InMemoryMetricReader()

    async def run() -> Result:
        async with AsyncConnectionPool(dsn(connection), max_size=8, open=False) as pool:
            engine = SearchEngine(
                pool,
                Shelf(WordCounter()),
                reranker or PrefersDeserts(),
                TracerProvider(),
                MeterProvider(metric_readers=[metrics]),
            )
            async with asyncio.timeout(5):
                return await engine.search(query)

    result = asyncio.run(run())
    data = metrics.get_metrics_data()
    counted = {
        (point.attributes["search.stage"], point.attributes["search.left_out.reason"]): point.value
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "travelamulet.search.left_out"
        for point in metric.data.data_points
    }
    return result, counted


@pytest.mark.parametrize("stage", ["words", "vectors"])
@pytest.mark.parametrize(
    ("search", "reason"), [(stuck, "slow"), (stopped, "slow"), (broken, "error")]
)
def test_one_list_is_enough_when_the_other_does_not_come(
    indexed: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    search: Callable[..., object],
    reason: str,
) -> None:
    monkeypatch.setattr(f"travelamulet_ai.search.engine.search_{stage}", search)
    query = Query("coral reef", budget=Budget(lists=0.3))
    result, counted = search_with(indexed, query)
    assert "Reef Town" in [place.title for place in result.places]
    assert result.left_out == {stage: reason}
    assert counted == {(stage, reason): 1}
    # What was left out is not re-used as the version of the index.
    assert (result.index is None) == (stage == "vectors")


def test_postgresql_stops_a_query_that_was_left_out(
    indexed: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def sleeps(connection: psycopg.AsyncConnection, *_: object) -> list:
        await connection.execute("SELECT pg_sleep(30)")
        return []

    monkeypatch.setattr("travelamulet_ai.search.engine.search_words", sleeps)

    async def run() -> None:
        async with AsyncConnectionPool(dsn(indexed), min_size=1, max_size=2, open=False) as pool:
            engine = SearchEngine(
                pool, Shelf(WordCounter()), PrefersDeserts(), TracerProvider(), MeterProvider()
            )
            # Two connections and three searches, so each one has to come back.
            for _ in range(3):
                async with asyncio.timeout(5):
                    result = await engine.search(Query("reef", budget=Budget(lists=0.3)))
                assert result.left_out == {"words": "slow"}
            if engine._stopping:
                await asyncio.wait(engine._stopping, timeout=5)

    asyncio.run(run())
    running = indexed.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(30)%' "
        "AND state = 'active' AND pid <> pg_backend_pid()"
    ).fetchone()
    assert running == (0,)


def test_a_slow_list_is_waited_for_when_the_other_found_nothing(
    indexed: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(*args: object) -> object:
        await asyncio.sleep(0.4)
        return await search_words(*args)  # type: ignore[arg-type]

    monkeypatch.setattr("travelamulet_ai.search.engine.search_words", slow)
    monkeypatch.setattr("travelamulet_ai.search.engine.search_vectors", empty)
    result, counted = search_with(indexed, Query("coral reef", budget=Budget(lists=0.1)))
    assert result.places
    assert (result.left_out, counted) == ({}, {})


def test_a_search_with_nothing_to_show_is_an_error(
    indexed: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("travelamulet_ai.search.engine.search_words", broken)
    monkeypatch.setattr("travelamulet_ai.search.engine.search_vectors", empty)
    with pytest.raises(psycopg.errors.OutOfMemory):
        search_with(indexed, Query("coral reef", budget=Budget(lists=0.1)))


def test_without_a_budget_a_search_is_whole_or_an_error(
    indexed: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("travelamulet_ai.search.engine.search_words", broken)
    with pytest.raises(psycopg.errors.OutOfMemory):
        search_with(indexed, Query("coral reef"))


def test_a_slow_reranker_is_left_out(indexed: psycopg.Connection) -> None:
    budget = Budget(lists=60, rerank=0.5)
    result, counted = search_with(indexed, Query("coral reef", budget=budget), SlowToRank(1.5))
    merged, _ = search_with(indexed, Query("coral reef", version=Version.HYBRID))
    assert [p.id for p in result.places] == [p.id for p in merged.places]
    assert result.left_out == {"rerank": "slow"}
    assert counted == {("rerank", "slow"): 1}


def test_no_time_is_left_for_the_reranker(indexed: psycopg.Connection) -> None:
    reranker = PrefersDeserts()
    result, _ = search_with(indexed, Query("reef", budget=Budget(rerank=0)), reranker)
    assert result.places
    assert result.left_out == {"rerank": "slow"}
    assert not reranker.seen


def test_a_broken_reranking_keeps_the_merged_order(
    indexed: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("travelamulet_ai.search.engine._texts", broken)
    result, _ = search_with(indexed, Query("coral reef", budget=Budget()))
    assert result.places
    assert result.left_out == {"rerank": "error"}
    with pytest.raises(psycopg.errors.OutOfMemory):
        search_with(indexed, Query("coral reef"))


def events_of(text: str) -> list[tuple[str, dict]]:
    blocks = [block for block in text.split("\n\n") if block and not block.startswith(":")]
    pairs = [block.split("\n") for block in blocks]
    return [(e.removeprefix("event: "), json.loads(d.removeprefix("data: "))) for e, d in pairs]


def test_an_answer_without_a_model_over_http(service: Service) -> None:
    trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    response = service.client.post(
        "/v3/answers",
        json={"question": "Snorkel on a coral reef, not in Hill Country", "new_field": 1},
        headers={"traceparent": f"00-{trace}-00f067aa0ba902b7-01"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    events = events_of(response.text)
    assert [name for name, _ in events] == ["start", "places", "done"]
    places = events[1][1]
    assert "wv-2" in [p["place_id"] for p in places["places"]]
    assert "wv-4" not in [p["place_id"] for p in places["places"]]
    assert events[2][1]["versions"]["index_version"] == 1

    names = {
        span.name
        for span in service.spans.get_finished_spans()
        if f"{span.context.trace_id:032x}" == trace
    }
    assert {"POST /v3/answers", "answer", "answer read", "answer search", "search rerank"} <= names


def test_an_older_api_is_still_answered(service: Service) -> None:
    response = service.client.post("/v2/answers", json={"question": "Snorkel on a coral reef"})
    assert [name for name, _ in events_of(response.text)] == ["start", "places", "done"]
    assert service.client.get("/v2/answers/version").status_code == 200


@pytest.mark.parametrize(
    "question", ["", " spaces ", "x" * 401, "two\nlines", "a\u0000b", "a\u2028b", None]
)
def test_a_question_that_breaks_the_contract_is_refused(service: Service, question: str) -> None:
    assert service.client.post("/v3/answers", json={"question": question}).status_code == 422


def test_the_version_without_a_model(service: Service) -> None:
    response = service.client.get("/v3/answers/version")
    assert response.json() == {"prompt_version": None, "model": None, "index_version": None}


def test_the_version_with_a_model(
    local_network: None,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANSWER_MODEL_PROVIDER", "local")
    monkeypatch.setenv("ANSWER_MODEL", "small:4b")
    with TestClient(create_app(Settings(), Telemetry(TracerProvider(), MeterProvider()))) as client:
        found = client.get("/v3/answers/version").json()
        assert found["model"] == "small:4b"
        assert found["prompt_version"].startswith("read-1-")
        # Not even search works, so the page offers a retry.
        assert client.post("/v3/answers", json={"question": "reef"}).status_code == 503
