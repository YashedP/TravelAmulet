"""One search, stage by stage."""

import asyncio
import logging
import time
from collections.abc import Collection, Coroutine, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import psycopg
from opentelemetry.metrics import MeterProvider
from opentelemetry.trace import Span, TracerProvider
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from travelamulet_ai.embedding import Embedder, embed_query
from travelamulet_ai.regions import Regions, read_regions
from travelamulet_ai.search.filters import Filters, allowed_places
from travelamulet_ai.search.ranking import ScoredPassage, ScoredPlace, fuse, group_by_place
from travelamulet_ai.search.rerank import Reranker
from travelamulet_ai.search.vectors import Index, active_index, complete_indexes, search_vectors
from travelamulet_ai.search.words import Statistics, read_statistics, search_words
from travelamulet_ai.wikivoyage.split import embedding_text

# Passages taken from each list. A place needs one good passage, so this gives far more than
# 20 places.
PASSAGES_PER_LIST = 100
STATISTICS_SECONDS = 600
# How often the service looks whether an index version with another model is ready.
MODELS_SECONDS = 15
_SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5)

# The index version that was read, for a list that has one, and the passages, best first.
type Found = tuple[Index | None, list[ScoredPassage]]

logger = logging.getLogger(__name__)


class Version(StrEnum):
    WORDS = "words"
    VECTORS = "vectors"
    HYBRID = "hybrid"
    HYBRID_RERANK = "hybrid_rerank"


class IndexNotReadyError(Exception):
    """There is no active index version, or its model is not here."""


class UnknownIndexError(Exception):
    """The search asked for an index version that does not exist or is not complete."""


class Models(Protocol):
    """Finds a model by its name. The first use may take a second, because it loads the model."""

    def find(self, name: str) -> Embedder | None: ...

    def keep(self, names: Collection[str]) -> None: ...


@dataclass(frozen=True, slots=True)
class Budget:
    """What each stage may take when somebody waits, in seconds since the search began.

    A stage that takes longer is left out if there is something to show without it. If there is
    not, the search goes on until its caller gives up. An ordinary search takes 1.2 seconds, and
    the target for places on the page is 3 (docs/reliability.md).
    """

    # From then on one list is enough: words or vectors.
    lists: float = 1.5
    # Then the merged order has to do. A slightly worse order beats a visitor who gives up.
    rerank: float = 2.8


@dataclass(frozen=True, slots=True)
class Query:
    text: str
    version: Version = Version.HYBRID_RERANK
    filters: Filters = field(default_factory=Filters)
    places: int = 10
    passages_per_place: int = 3
    rerank: int = 20
    # Leave out what is slow or fails, and the re-ranking when others already wait for it. Without
    # a budget a search is whole or an error, which is what a measurement needs.
    budget: Budget | None = None
    # An index version that is ready, to compare it with the active one.
    index: int | None = None


@dataclass(frozen=True, slots=True)
class FoundPassage:
    id: str
    section_path: str
    text: str
    score: float


@dataclass(frozen=True, slots=True)
class FoundPlace:
    id: str
    title: str
    url: str
    kind: str
    country: str | None
    breadcrumb: str
    score: float
    passages: list[FoundPassage]


@dataclass(frozen=True, slots=True)
class Result:
    places: list[FoundPlace]
    index: Index | None
    stage_seconds: dict[str, float]
    # What a budget left out, and why: "words", "vectors", or "rerank", and "slow", "error", or
    # "busy".
    left_out: dict[str, str] = field(default_factory=dict)


class _Stages:
    """Times each stage once: as a span, as a metric, and in the result."""

    def __init__(self, engine: "SearchEngine", version: Version, whole: Span) -> None:
        self.started = time.perf_counter()
        self.seconds: dict[str, float] = {}
        self.left_out: dict[str, str] = {}
        self._engine = engine
        self._version = version
        self._whole = whole

    @contextmanager
    def __call__(self, name: str) -> Iterator[Span]:
        started = time.perf_counter()
        with self._engine.tracer.start_as_current_span(f"search {name}") as span:
            try:
                yield span
            finally:
                seconds = time.perf_counter() - started
                self.seconds[name] = seconds
                span.set_attribute("search.stage.duration", seconds)
                self._whole.set_attribute(f"search.{name}.duration", seconds)
                self._engine.stage_duration.record(
                    seconds, {"search.stage": name, "search.version": self._version.value}
                )

    def leave_out(self, name: str, reason: str) -> None:
        self.left_out[name] = reason
        self._whole.set_attribute(f"search.{name}.left_out", reason)
        self._engine.left_out.add(1, {"search.stage": name, "search.left_out.reason": reason})

    def note(self, name: str, value: int | bool | str) -> None:
        self._whole.set_attribute(name, value)


class SearchEngine:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        models: Models,
        reranker: Reranker,
        tracer_provider: TracerProvider,
        meter_provider: MeterProvider,
    ) -> None:
        self._pool = pool
        self._models = models
        self._reranker = reranker
        # The model already uses several cores for one question. Two at once only slow each other.
        self._rerank_turn = asyncio.Semaphore(1)
        self._reranks = 0  # Running and waiting.
        # Queries that nobody waits for any more, until PostgreSQL has stopped them.
        self._stopping: set[asyncio.Task[Found]] = set()
        self._statistics: Statistics | None = None
        self._statistics_read = 0.0
        self.tracer = tracer_provider.get_tracer(__name__)
        meter = meter_provider.get_meter(__name__)
        self.duration = meter.create_histogram(
            "travelamulet.search.duration",
            unit="s",
            description="Time of one search",
            explicit_bucket_boundaries_advisory=_SECONDS,
        )
        self.stage_duration = meter.create_histogram(
            "travelamulet.search.stage.duration",
            unit="s",
            description="Time of one stage of a search",
            explicit_bucket_boundaries_advisory=_SECONDS,
        )

        self.reranks = meter.create_counter(
            "travelamulet.search.reranks",
            unit="{search}",
            description="Searches that were to be re-ranked, by whether they were and why not",
        )
        self.left_out = meter.create_counter(
            "travelamulet.search.left_out",
            unit="{stage}",
            description="Stages that a search went on without, by stage and reason",
        )

    async def check(self) -> Index:
        """Raise unless a search could be answered now."""
        async with self._pool.connection() as connection:
            index = await active_index(connection)
        if index is None:
            raise IndexNotReadyError("no index version is active")
        await self._embedder(index)
        return index

    async def prepare_models(self) -> None:
        """Load the models of the complete index versions, and forget the others.

        So a version that becomes active finds its model here, and no visitor waits for it.
        """
        async with self._pool.connection() as connection:
            names = {index.model for index in await complete_indexes(connection)}
        for name in names:
            await asyncio.to_thread(self._models.find, name)
        self._models.keep(names)

    async def prepare_models_forever(self) -> None:
        while True:
            try:
                await self.prepare_models()
            except (PoolTimeout, psycopg.Error):
                logger.warning("the index versions could not be read", exc_info=True)
            await asyncio.sleep(MODELS_SECONDS)

    async def _embedder(self, index: Index) -> Embedder:
        embedder = await asyncio.to_thread(self._models.find, index.model)
        if embedder is None:
            raise IndexNotReadyError(f"index version {index.id} needs {index.model}")
        return embedder

    async def regions(self) -> Regions:
        """The names of all places, for reading a question."""
        async with self._pool.connection() as connection:
            return await read_regions(connection)

    async def search(self, query: Query) -> Result:
        started = time.perf_counter()
        with self.tracer.start_as_current_span("search") as span:
            span.set_attribute("search.version", query.version.value)
            stages = _Stages(self, query.version, span)
            result = await self._search(query, stages)
            span.set_attribute("search.places", len(result.places))
        self.duration.record(time.perf_counter() - started, {"search.version": query.version.value})
        return result

    async def _search(self, query: Query, stages: _Stages) -> Result:
        with stages("limits"):
            async with self._pool.connection() as connection:
                allowed = await allowed_places(connection, query.filters)
                statistics = await self._current_statistics(connection)

        index: Index | None = None
        by_words: list[ScoredPassage] = []
        by_vectors: list[ScoredPassage] = []
        if query.version is Version.WORDS:
            _, by_words = await self._words(query, stages, statistics, allowed)
        elif query.version is Version.VECTORS:
            index, by_vectors = await self._vectors(query, stages, allowed)
        else:
            found = await self._both(
                stages,
                query.budget,
                words=self._words(query, stages, statistics, allowed),
                vectors=self._vectors(query, stages, allowed),
            )
            _, by_words = found["words"]
            index, by_vectors = found["vectors"]

        if query.version in (Version.WORDS, Version.VECTORS):
            passages = by_words or by_vectors
        else:
            with stages("merge"):
                passages = fuse([by_words, by_vectors])

        # Text that speaks to a model is neither read by one nor shown as a source.
        async with self._pool.connection() as connection:
            flagged = await _flagged(connection, [passage.id for passage in passages])
        passages = [passage for passage in passages if passage.id not in flagged]
        stages.note("search.passages.flagged", len(flagged))

        if query.version is Version.HYBRID_RERANK:
            passages = await self._rerank_in_time(query, stages, passages)
        with stages("load"):
            async with self._pool.connection() as connection:
                places = group_by_place(passages)[: query.places]
                found = await _load(connection, places, query.passages_per_place)
        return Result(found, index, stages.seconds, stages.left_out)

    async def _both(
        self, stages: _Stages, budget: Budget | None, **lists: Coroutine[Any, Any, Found]
    ) -> dict[str, Found]:
        """Wait for both lists, or with a budget for what is worth waiting for.

        A list that is left out is empty, and merging goes on without it.
        """
        tasks = {name: asyncio.create_task(search) for name, search in lists.items()}
        found: dict[str, Found] = {}
        failed: dict[str, psycopg.Error] = {}
        try:
            while waiting := [task for name, task in tasks.items() if name not in found | failed]:
                left = None
                if budget and any(passages for _, passages in found.values()):
                    left = max(0, budget.lists - (time.perf_counter() - stages.started))
                done, _ = await asyncio.wait(
                    waiting, timeout=left, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    break
                for name, task in tasks.items():
                    if task not in done:
                        continue
                    try:
                        found[name] = task.result()
                    except psycopg.Error as error:  # An empty pool is one too.
                        if budget is None:
                            raise
                        failed[name] = error
        finally:
            for task in tasks.values():
                self._stop(task)
        if failed and not any(passages for _, passages in found.values()):
            raise next(iter(failed.values()))
        for name in tasks.keys() - found.keys():
            error = failed.get(name)
            slow = error is None or isinstance(error, psycopg.errors.QueryCanceled)
            stages.leave_out(name, "slow" if slow else "error")
            found[name] = (None, [])
        return found

    def _stop(self, task: asyncio.Task[Found]) -> None:
        """Cancel without waiting: psycopg first asks PostgreSQL to stop, which may take a while."""
        if task.done():
            if not task.cancelled():
                task.exception()  # Seen, so asyncio does not complain about it.
            return
        task.cancel()
        self._stopping.add(task)
        task.add_done_callback(self._stopping.discard)

    async def _current_statistics(self, connection: psycopg.AsyncConnection) -> Statistics:
        now = time.monotonic()
        if self._statistics is None or now - self._statistics_read > STATISTICS_SECONDS:
            self._statistics = await read_statistics(connection)
            self._statistics_read = now
        return self._statistics

    async def _words(
        self,
        query: Query,
        stages: _Stages,
        statistics: Statistics,
        allowed: Sequence[str] | None,
    ) -> Found:
        with stages("words"):
            async with self._pool.connection() as connection:
                rows = await search_words(
                    connection, query.text, statistics, query.filters, allowed, PASSAGES_PER_LIST
                )
        return None, [ScoredPassage(*row) for row in rows]

    async def _vectors(self, query: Query, stages: _Stages, allowed: Sequence[str] | None) -> Found:
        # The version is chosen once. The model and the table both follow from it, so a search
        # during a switch is answered by the old version or the new one, and never by a mixture.
        index = await self._choose_index(query.index)
        stages.note("search.index.id", index.id)
        stages.note("search.index.model", index.model)
        embedder = await self._embedder(index)
        with stages("embed"):
            vector = await asyncio.to_thread(embed_query, embedder, query.text)
        with stages("vectors"):
            async with self._pool.connection() as connection:
                rows = await search_vectors(
                    connection, index, vector, query.filters, allowed, PASSAGES_PER_LIST
                )
        return index, [ScoredPassage(*row) for row in rows]

    async def _choose_index(self, version_id: int | None) -> Index:
        async with self._pool.connection() as connection:
            indexes = await complete_indexes(connection)
        if version_id is None:
            chosen = next((index for index in indexes if index.active), None)
            if chosen is None:
                raise IndexNotReadyError("no index version is active")
            return chosen
        chosen = next((index for index in indexes if index.id == version_id), None)
        if chosen is None:
            raise UnknownIndexError(f"index version {version_id} is not ready")
        return chosen

    async def _rerank_in_time(
        self, query: Query, stages: _Stages, passages: list[ScoredPassage]
    ) -> list[ScoredPassage]:
        """Re-rank, or with a budget keep the merged order when that would take too long."""
        skipped = ""
        left = None
        if query.budget:
            left = query.budget.rerank - (time.perf_counter() - stages.started)
            if self._reranks > 1:
                skipped = "busy"
            elif left <= 0:
                skipped = "slow"
        if not skipped:
            try:
                async with asyncio.timeout(left):
                    passages = await self._rerank(query, stages, passages)
            except (TimeoutError, psycopg.Error) as error:
                if query.budget is None:
                    raise
                slow = isinstance(error, TimeoutError | psycopg.errors.QueryCanceled)
                skipped = "slow" if slow else "error"
        if skipped:
            stages.leave_out("rerank", skipped)
        stages.note("search.rerank.skipped", bool(skipped))
        self.reranks.add(1, {"search.reranked": not skipped, "search.rerank.skip_reason": skipped})
        return passages

    async def _rerank(
        self, query: Query, stages: _Stages, passages: Sequence[ScoredPassage]
    ) -> list[ScoredPassage]:
        """Order the best passages again. The others keep their order behind them, with score 0."""
        candidates = passages[: query.rerank]
        self._reranks += 1
        try:
            return await self._rerank_now(query, stages, passages, candidates)
        finally:
            self._reranks -= 1

    async def _rerank_now(
        self,
        query: Query,
        stages: _Stages,
        passages: Sequence[ScoredPassage],
        candidates: Sequence[ScoredPassage],
    ) -> list[ScoredPassage]:
        with stages("rerank") as span:
            span.set_attribute("search.rerank.passages", len(candidates))
            async with self._pool.connection() as connection:
                texts = await _texts(connection, [passage.id for passage in candidates])
            candidates = [passage for passage in candidates if passage.id in texts]
            await self._rerank_turn.acquire()
            scoring = asyncio.ensure_future(
                asyncio.to_thread(
                    self._reranker.score, query.text, [texts[p.id] for p in candidates]
                )
            )
            # A thread cannot be stopped. Whoever gives up on it leaves, and the turn ends with it.
            scoring.add_done_callback(lambda _: self._rerank_turn.release())
            scores = await asyncio.shield(scoring)
        ranked = [
            ScoredPassage(passage.id, passage.place_id, score)
            for passage, score in zip(candidates, scores, strict=True)
        ]
        ranked.sort(key=lambda passage: (-passage.score, passage.id))
        rest = [ScoredPassage(p.id, p.place_id, 0.0) for p in passages[query.rerank :]]
        return ranked + rest


async def _flagged(connection: psycopg.AsyncConnection, ids: Sequence[str]) -> set[str]:
    cursor = await connection.execute(
        "SELECT passage_id::text FROM passage_flags WHERE passage_id = ANY(%s::uuid[])",
        (list(ids),),
    )
    return {row[0] for row in await cursor.fetchall()}


async def _texts(connection: psycopg.AsyncConnection, ids: Sequence[str]) -> dict[str, str]:
    cursor = await connection.execute(
        """SELECT id::text, breadcrumb, section_path, text FROM passages
           WHERE id = ANY(%s::uuid[])""",
        (list(ids),),
    )
    return {row[0]: embedding_text(*row[1:]) for row in await cursor.fetchall()}


async def _load(
    connection: psycopg.AsyncConnection, places: Sequence[ScoredPlace], passages_per_place: int
) -> list[FoundPlace]:
    """Fetch what the answer shows. Something deleted since the search is left out."""
    cursor = await connection.execute(
        "SELECT id, title, url, kind, country, breadcrumb FROM places WHERE id = ANY(%s)",
        ([place.id for place in places],),
    )
    facts = {row[0]: row for row in await cursor.fetchall()}
    chosen = {place.id: place.passages[:passages_per_place] for place in places}
    cursor = await connection.execute(
        "SELECT id::text, section_path, text FROM passages WHERE id = ANY(%s::uuid[])",
        ([passage.id for found in chosen.values() for passage in found],),
    )
    texts = {row[0]: row[1:] for row in await cursor.fetchall()}
    return [
        FoundPlace(
            *facts[place.id],
            score=place.score,
            passages=[
                FoundPassage(passage.id, *texts[passage.id], score=passage.score)
                for passage in chosen[place.id]
                if passage.id in texts
            ],
        )
        for place in places
        if place.id in facts
    ]
