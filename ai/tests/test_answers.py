"""Whole answers: every ending of docs/internal-api.md, with scripted model replies."""

import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from datetime import UTC, datetime
from typing import Any

import anyio
import psycopg
import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travelamulet_ai.answers.api import REGIONS_SECONDS, RegionCache, encode
from travelamulet_ai.answers.events import Event
from travelamulet_ai.answers.graph import PROMPT_VERSION, Deps, Limits, answer
from travelamulet_ai.answers.observe import AnswerObserver
from travelamulet_ai.llm import ModelClient, ModelSettings, Unavailable
from travelamulet_ai.llm.budget import Budget
from travelamulet_ai.llm.fake import FakeProvider, Scripted
from travelamulet_ai.llm.provider import ProviderCall, ProviderError, Reply
from travelamulet_ai.llm.types import ToolCall
from travelamulet_ai.regions import Regions
from travelamulet_ai.search.engine import FoundPassage, FoundPlace, Query, Result
from travelamulet_ai.search.vectors import Index

pytestmark = pytest.mark.anyio

QUESTION = "Somewhere warm in February with good climbing, safe to go alone"
CLIMB = "Over 700 bolted routes on limestone. The best time to climb is in the winter months."
ADVICE = "Exercise increased caution in Thailand due to unrest.\nSome areas have more risk."
FAILED = ProviderError("provider_error", retryable=False, may_be_billed=False)


def place(id_: str, title: str, *texts: str, kind: str = "city", above: str = "Asia") -> FoundPlace:
    passages = [FoundPassage(f"{id_}-p{n}", "Do", text, 0.9) for n, text in enumerate(texts)]
    return FoundPlace(id_, title, "", kind, "Thailand", f"{above} > {title}", 0.9, passages)


PLACES = [
    place("wv-1", "Rai Leh", CLIMB, "Solo travellers feel safe here, and the beach is quiet."),
    place("wv-2", "Kalymnos", "Climbing on tufas is possible from March to November."),
    place("wv-3", "Cold Rock", "Granite climbing with a view of the glacier."),
]


class FakeWorld:
    """Search and tools with fixed answers. It writes down what it was asked."""

    def __init__(self, places: Sequence[FoundPlace] = PLACES) -> None:
        self.places = list(places)
        self.queries: list[Query] = []
        self.calls: list[ToolCall] = []
        self.error: Exception | None = None
        self.highs = {"wv-1": 31.0, "wv-2": 24.0, "wv-3": 2.0}
        self.level = 2
        self.left_out: dict[str, str] = {}

    async def search(self, query: Query) -> Result:
        self.queries.append(query)
        if self.error:
            raise self.error
        index = Index(7, "test-model", 3)
        return Result(self.places[: query.places], index, {}, self.left_out)

    async def run(self, call: ToolCall) -> str:
        self.calls.append(call)
        id_ = json.loads(call.arguments)["place_id"]
        if call.name == "get_climate":
            if id_ not in self.highs:
                return json.dumps({"status": "unavailable", "reason": "source_limit"})
            month = {"high_c": self.highs[id_], "low_c": 1, "wet_days": 3}
            return json.dumps(
                {"status": "ok", "months": [month | {"month": n} for n in range(1, 13)]}
            )
        return json.dumps(
            {
                "status": "ok",
                "country": "Thailand",
                "level": self.level,
                "label": "Exercise increased caution",
                "summary": ADVICE,
                "url": "https://travel.state.gov/thailand",
                "issued_at": "2026-07-07T00:00:00Z",
            }
        )


READ: dict[str, Any] = {
    "thought": "A climbing trip.",
    "verdict": "answerable",
    "months": [2],
    "regions": [],
    "not_regions": [],
    "budget_amount": None,
    "budget_currency": None,
    "budget_period": None,
    "budget_level": None,
    "trip_days": None,
    "traveller": "solo",
    "place_kind": None,
    "temperature": "warm",
    "dry": False,
    "needs": [
        {"words": "warm in February", "label": "Warm in February", "kind": "weather"},
        {"words": "good climbing", "label": "Good climbing", "kind": "guide"},
        {"words": "safe to go alone", "label": "Safe alone", "kind": "safety"},
    ],
}
SELECT = {"thought": "Two fit.", "answerable": True, "best": [1, 2]}
WRITE = {
    "claims": [
        {
            "place": 1,
            "need": "good-climbing",
            "passage": 1,
            "quote": "Over 700 bolted routes on limestone",
            "kind": "support",
            "text": "There are over 700 bolted limestone routes",
        },
        {
            "place": 1,
            "need": "safe-alone",
            "passage": 2,
            "quote": "Solo travellers feel safe here",
            "kind": "support",
            "text": "Solo travellers feel safe here.",
        },
        {
            "place": 2,
            "need": "good-climbing",
            "passage": 3,
            "quote": "Climbing on tufas is possible from March to November",
            "kind": "caution",
            "text": "Climbing is possible from March to November only.",
        },
        {
            "place": 1,
            "need": "good-climbing",
            "passage": 1,
            "quote": "the finest climbing in the world",
            "kind": "support",
            "text": "It has the finest climbing in the world.",
        },
    ]
}


class Kit:
    def __init__(self) -> None:
        self.spans = InMemorySpanExporter()
        self.metrics = InMemoryMetricReader()
        self.tracers = TracerProvider()
        self.tracers.add_span_processor(SimpleSpanProcessor(self.spans))
        self.meters = MeterProvider(metric_readers=[self.metrics])

    def deps(
        self,
        world: FakeWorld,
        script: Sequence[Any] | None = None,
        *,
        provider: Any = None,
        budget: Budget | None = None,
        limits: Limits | None = None,
    ) -> Deps:
        rows = [("wv-9", "Asia", "continent", None), ("wv-1", "Rai Leh", "city", "wv-9")]
        rows += [("wv-8", "Thailand", "country", "wv-9"), ("wv-7", "Krabi", "city", "wv-8")]

        async def regions() -> Regions:
            return Regions(rows)

        async def index_version() -> int:
            return 7

        if script is not None:
            steps = [s if isinstance(s, Scripted) else json.dumps(s) for s in script]
            provider = FakeProvider(steps)
        self.provider = provider
        settings = ModelSettings()
        return Deps(
            search=world,
            tools=world,
            model=ModelClient(
                provider, settings, budget or Budget(None, 200, 1), self.tracers, self.meters
            ),
            model_name=provider.model if provider else None,
            regions=regions,
            index_version=index_version,
            observe=AnswerObserver(self.tracers, self.meters),
            limits=limits or Limits(),
        )


@pytest.fixture
def kit() -> Kit:
    return Kit()


async def ask(
    deps: Deps, question: str = QUESTION, *, write: bool = True, candidates: bool = False
) -> list[Event]:
    stream = answer(deps, question, write=write, candidates=candidates)
    events = [event async for event in stream]
    check_contract(question, events)
    return events


def names(events: Sequence[Event]) -> str:
    """The events in order, repeats once: "start places lead claim done"."""
    found: list[str] = []
    for event in events:
        if not found or found[-1] != event.name:
            found.append(event.name)
    return " ".join(found)


def check_contract(question: str, events: Sequence[Event]) -> None:
    """What the Go API refuses. See `take` in internal/service/answer_work.go."""
    first, last = events[0], events[-1]
    assert first.name == "start"
    assert last.name in ("done", "error")
    assert sum(e.name in ("start", "done", "error") for e in events) == 2
    needs = first.data["needs"]
    assert len(needs) <= 5
    assert len({n["id"] for n in needs}) == len(needs)
    assert sum(n["kind"] == "weather" for n in needs) <= (1 if first.data["month"] else 0)
    phrases = first.data["phrases"]
    assert not phrases or "".join(p["text"] for p in phrases) == question
    placed = [e for e in events if e.name == "places"]
    assert len(placed) <= 1
    texts: dict[str, str] = {}
    ids: list[str] = []
    if placed:
        data = placed[0].data
        assert 1 <= len(data["places"]) <= 5
        texts = {p["id"]: p["text"] for p in data["passages"]}
        ids = [p["place_id"] for p in data["places"]]
        cites = [m for p in data["places"] for m in p["matches"]]
        assert all(1 <= len(p["matches"]) <= 3 for p in data["places"])
    else:
        cites = []
    cites += [e.data["cite"] for e in events if e.name in ("lead", "claim") and e.data["cite"]]
    for cite in cites:
        text = texts[cite["passage_id"]]
        assert "quote" not in cite or text[cite["start"] : cite["end"]] == cite["quote"]
    claims = [e.data for e in events if e.name == "claim"]
    assert all(c["place_id"] in ids and c["cite"] and c["text"] for c in claims)
    assert all(c["need_id"] in {n["id"] for n in needs} for c in claims)
    ranks = [(ids.index(c["place_id"]), c["kind"] == "caution") for c in claims]
    assert ranks == sorted(ranks)
    if last.name == "done":
        answered = last.data["outcome"] == "answered"
        assert answered == (last.data["decline_reason"] is None)
        assert bool(placed) == (answered or last.data["decline_reason"] == "not_supported")
        written = [e for e in events if e.name in ("start", "mode")][-1].data["mode"] == "written"
        assert any(e.name in ("lead", "claim") for e in events) == (answered and written)


async def test_a_written_answer(kit: Kit) -> None:
    world = FakeWorld()
    events = await ask(kit.deps(world, [READ, SELECT, WRITE]))

    assert names(events) == "start places lead claim done"
    start, places = events[0].data, events[1].data
    assert (start["mode"], start["reason"], start["month"]) == ("written", None, 2)
    # Cold Rock has 2 °C in February, so the model never saw it.
    assert [p["place_id"] for p in places["places"]] == ["wv-1", "wv-2"]
    assert not any("Cold Rock" in turn.text for c in kit.provider.calls for turn in c.turns)
    assert "".join(e.data["text"] for e in events if e.name == "lead") == (
        "Rai Leh fits best. Solo travellers feel safe here."
    )
    claims = [e.data for e in events if e.name == "claim"]
    assert [(c["place_id"], c["need_id"], c["kind"]) for c in claims] == [
        ("wv-1", "good-climbing", "support"),
        ("wv-1", "safe-alone", "support"),
        ("wv-1", "safe-alone", "caution"),
        ("wv-2", "good-climbing", "caution"),
        ("wv-2", "safe-alone", "caution"),
    ]
    # The advisory's words come from the tool, and its passage is one of the sources.
    assert claims[2]["text"] == (
        "The US State Department's advice is level 2 of 4: exercise increased caution."
    )
    assert claims[2]["cite"]["passage_id"] == "advisory-thailand"
    assert events[-1].data["versions"] == {
        "prompt_version": PROMPT_VERSION,
        "model": "fake-model",
        "index_version": 7,
    }


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ([READ, SELECT, WRITE], "start candidates places lead claim done"),
        ([READ, SELECT | {"answerable": False}], "start candidates done"),
        ([READ, Scripted(error=FAILED)], "start candidates places mode done"),
        ([READ, SELECT, Scripted(error=FAILED)], "start candidates places mode done"),
        ([READ, SELECT, {"claims": []}], "start candidates places done"),
        # Without the model there is nothing to wait for.
        ([Scripted(error=FAILED)], "start places done"),
        ([READ | {"verdict": "not_travel"}], "start done"),
        (None, "start places done"),
    ],
)
async def test_what_search_found_comes_before_the_choice(
    kit: Kit, script: list | None, expected: str
) -> None:
    assert names(await ask(kit.deps(FakeWorld(), script), candidates=True)) == expected


async def test_candidates_are_in_the_order_of_search(kit: Kit) -> None:
    script = [READ, SELECT | {"best": [2]}, WRITE]
    events = await ask(kit.deps(FakeWorld(), script), candidates=True)

    found, places = events[1].data, events[2].data
    # What the numbers of a tool rule out is no candidate either.
    assert [p["place_id"] for p in found["places"]] == ["wv-1", "wv-2"]
    assert [p["place_id"] for p in places["places"]] == ["wv-2"]
    texts = {p["id"]: p["text"] for p in found["passages"]}
    for match in (m for p in found["places"] for m in p["matches"]):
        assert texts[match["passage_id"]][match.get("start", 0) :].startswith(
            match.get("quote", "")
        )
    # The model was asked for its choice only after they were sent.
    assert len(kit.provider.calls) == 3


async def test_the_calls_that_read_passages_have_no_tools(kit: Kit) -> None:
    await ask(kit.deps(FakeWorld(), [READ, SELECT, WRITE]))

    assert [len(call.tools) for call in kit.provider.calls] == [0, 0, 0]
    assert all(call.schema for call in kit.provider.calls)


async def test_the_trace_of_an_answer(kit: Kit) -> None:
    await ask(kit.deps(FakeWorld(), [READ, SELECT, WRITE]))

    spans = {span.name: span for span in kit.spans.get_finished_spans()}
    whole = spans["answer"]
    steps = ["read", "search", "check", "select", "gather", "publish", "write", "finish"]
    assert [s.name for s in kit.spans.get_finished_spans() if s.name.startswith("answer ")] == [
        f"answer {step}" for step in steps
    ]
    assert {span.context.trace_id for span in spans.values()} == {whole.context.trace_id}
    found = whole.attributes or {}
    assert found["travelamulet.ending"] == "written"
    assert found["travelamulet.index.version"] == 7
    assert found["travelamulet.prompt.version"] == PROMPT_VERSION
    written = spans["answer write"].attributes or {}
    assert written["travelamulet.claims.written"] == 4
    assert written["travelamulet.claims.verified"] == 3
    assert written["travelamulet.claims.dropped.quote_not_found"] == 1
    everything = json.dumps([dict(s.attributes or {}) for s in spans.values()], default=str)
    assert "climbing" not in everything
    data = kit.metrics.get_metrics_data()
    points = [p for r in data.resource_metrics for s in r.scope_metrics for m in s.metrics
              for p in m.data.data_points]  # fmt: skip
    assert "wv-1" not in json.dumps([dict(p.attributes) for p in points])


async def test_without_a_model_the_search_results_are_the_answer(kit: Kit) -> None:
    world = FakeWorld()
    events = await ask(kit.deps(world))

    assert names(events) == "start places done"
    assert events[0].data["reason"] == "model_unavailable"
    assert events[0].data["month"] == 2
    assert [p["place_id"] for p in events[1].data["places"]] == ["wv-1", "wv-2"]
    assert events[1].data["places"][0]["matches"][0] == {"passage_id": "wv-1-p0"}
    assert events[-1].data["versions"]["model"] is None


async def test_a_visitor_without_answers_left_costs_nothing(kit: Kit) -> None:
    deps = kit.deps(FakeWorld(), [])
    events = await ask(deps, write=False)

    assert names(events) == "start places done"
    assert (events[0].data["mode"], events[0].data["reason"]) == ("search_only", None)
    assert kit.provider.calls == []


class NoBudget(Budget):
    def __init__(self, after: int) -> None:
        super().__init__(None, 200, 1)
        self._left = after

    async def reserve(self, *args: Any, **options: Any) -> Any:
        self._left -= 1
        if self._left < 0:
            return Unavailable("budget_exhausted", datetime(2026, 12, 24, tzinfo=UTC))
        return await super().reserve(*args, **options)


async def test_the_budget_is_used_up_before_the_start(kit: Kit) -> None:
    events = await ask(kit.deps(FakeWorld(), [READ], budget=NoBudget(0)))

    assert names(events) == "start places done"
    assert events[0].data["reason"] == "daily_limit"
    assert events[0].data["resets_at"] == "2026-12-24T00:00:00+00:00"


async def test_the_budget_is_used_up_on_the_way(kit: Kit) -> None:
    events = await ask(kit.deps(FakeWorld(), [READ, SELECT], budget=NoBudget(2)))

    assert names(events) == "start places mode done"
    assert events[2].data["reason"] == "daily_limit"
    assert events[2].data["resets_at"]


@pytest.mark.parametrize("before", [[READ], [READ, SELECT]])
async def test_a_model_that_fails_midway_leaves_the_search_results(
    kit: Kit, before: list[dict]
) -> None:
    events = await ask(kit.deps(FakeWorld(), [*before, Scripted(error=FAILED)]))

    assert names(events) == "start places mode done"
    assert events[0].data["mode"] == "written"
    assert events[2].data == {
        "mode": "search_only",
        "reason": "model_unavailable",
        "resets_at": None,
    }
    assert events[-1].data["versions"]["prompt_version"] is None


async def test_too_few_true_claims_are_no_good_information(kit: Kit) -> None:
    lies = {"claims": [WRITE["claims"][3], WRITE["claims"][0]]}  # One of two is true.
    events = await ask(kit.deps(FakeWorld(), [READ, SELECT, lies]))

    assert names(events) == "start places done"
    done = events[-1].data
    assert (done["outcome"], done["decline_reason"]) == ("no_information", "not_supported")
    assert "do not clearly answer" in done["not_checked"]
    assert done["versions"]["prompt_version"]


@pytest.mark.parametrize(
    ("read", "select", "reason"),
    [
        ({"verdict": "impossible"}, {"answerable": False}, "impossible"),
        ({"verdict": "personal_advice"}, None, "personal_advice"),
        ({}, {"answerable": False, "best": [1]}, "not_in_guide"),
        ({}, {"best": []}, "not_in_guide"),
        ({}, {"best": [44, -1]}, "not_in_guide"),
    ],
)
async def test_no_good_information(kit: Kit, read: dict, select: dict | None, reason: str) -> None:
    script = [READ | read] + ([SELECT | select] if select is not None else [])
    events = await ask(kit.deps(FakeWorld(), script))

    assert names(events) == "start done"
    done = events[-1].data
    assert (done["outcome"], done["decline_reason"]) == ("no_information", reason)
    assert done["not_checked"]
    assert done["versions"]["index_version"] == 7


async def test_a_doubt_of_the_reader_is_settled_by_the_passages(kit: Kit) -> None:
    read = READ | {"verdict": "impossible"}
    assert names(await ask(kit.deps(FakeWorld(), [read, SELECT, WRITE]))).startswith(
        "start places lead"
    )


async def test_nothing_was_found(kit: Kit) -> None:
    events = await ask(kit.deps(FakeWorld([])))
    assert names(events) == "start done"
    assert events[-1].data["decline_reason"] == "not_in_guide"


async def test_an_invented_place_has_no_answer(kit: Kit) -> None:
    events = await ask(kit.deps(FakeWorld()), "What are the best sights in Wakanda?")
    assert events[-1].data["decline_reason"] == "unknown_place"


@pytest.mark.parametrize(
    ("question", "suggested"),
    [
        ("What are the best sights in Wakanda?", None),
        ("Temples in Thialand", "Temples in Thailand"),
        # Two unknown names: which of them is wrong?
        ("Temples in Thialand or in Wakanda", None),
    ],
)
async def test_a_misspelled_place_is_put_right(
    kit: Kit, question: str, suggested: str | None
) -> None:
    done = (await ask(kit.deps(FakeWorld()), question))[-1].data
    assert (done["decline_reason"], done["suggested_question"]) == ("unknown_place", suggested)


@pytest.mark.parametrize("script", [None, []])
async def test_a_question_that_fits_everywhere_costs_nothing(kit: Kit, script: list | None) -> None:
    world = FakeWorld()
    events = await ask(kit.deps(world, script), "somewhere nice")
    assert names(events) == "start done"
    assert events[-1].data["decline_reason"] == "too_vague"
    assert not world.queries


async def test_no_place_keeps_to_the_limits(kit: Kit) -> None:
    world = FakeWorld()
    world.highs = dict.fromkeys(world.highs, 5.0)
    events = await ask(kit.deps(world))
    assert events[-1].data["decline_reason"] == "limits_not_met"


async def test_an_unknown_climate_is_said_and_not_guessed(kit: Kit) -> None:
    world = FakeWorld()
    world.highs = {"wv-1": 30.0}
    events = await ask(kit.deps(world, [READ, SELECT, WRITE]))

    assert events[-1].data["not_checked"] == "The usual weather is not known for Kalymnos."


async def test_a_country_is_not_judged_by_one_town(kit: Kit) -> None:
    world = FakeWorld([place("wv-3", "Chile", CLIMB, kind="country"), *PLACES[:1]])
    events = await ask(kit.deps(world))
    assert [p["place_id"] for p in events[1].data["places"]] == ["wv-1", "wv-3"]


async def test_do_not_travel_is_no_answer_to_a_question_about_safety(kit: Kit) -> None:
    world = FakeWorld()
    world.level = 4
    events = await ask(kit.deps(world), "Is climbing safe for a solo woman?")
    assert events[-1].data["decline_reason"] == "limits_not_met"


async def test_an_empty_corner_is_widened_and_that_is_said(kit: Kit) -> None:
    read = READ | {"regions": ["Krabi"], "months": [], "temperature": None}
    world = FakeWorld(PLACES[:2])
    events = await ask(
        kit.deps(world, [read, SELECT, WRITE]), "good climbing in Krabi, safe to go alone"
    )

    assert [q.filters.region_in for q in world.queries[:2]] == [("Krabi",), ("Thailand",)]
    assert "places elsewhere in Thailand are included" in events[-1].data["not_checked"]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError(), "timeout"),
        (psycopg.OperationalError(), "search_unavailable"),
    ],
)
async def test_search_fails_after_the_start(kit: Kit, error: Exception, code: str) -> None:
    world = FakeWorld()
    world.error = error
    events = await ask(kit.deps(world))
    assert names(events) == "start error"
    assert events[-1].data == {"code": code}


async def test_an_answer_says_what_the_search_left_out(kit: Kit) -> None:
    world = FakeWorld()
    world.left_out = {"words": "slow", "rerank": "busy"}
    events = await ask(kit.deps(world))
    assert names(events) == "start places done"
    assert events[-1].data["left_out"] == ["rerank", "words"]
    # The answer itself may leave out what is slow. Measurements may not.
    assert all(query.budget for query in world.queries)

    world.left_out = {}
    assert (await ask(kit.deps(world)))[-1].data["left_out"] == []


async def test_the_list_of_places_is_read_again_while_the_old_one_serves() -> None:
    old, new = Regions([("wv-1", "Old", "city", None)]), Regions([("wv-1", "New", "city", None)])
    replies: list[Regions | Exception] = [psycopg.OperationalError(), old, new]
    released = asyncio.Event()
    released.set()

    async def read() -> Regions:
        await released.wait()
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    cache = RegionCache(read)
    with pytest.raises(psycopg.OperationalError):
        await cache.get()
    assert await asyncio.gather(cache.get(), cache.get()) == [old, old]

    released.clear()
    cache._read_at -= REGIONS_SECONDS
    assert await cache.get() is old
    released.set()
    await cache.start_reading()
    assert await cache.get() is new


class Hanging:
    """A provider that never answers, and notices when nobody waits any more."""

    name = "fake"
    model = "fake-model"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.stopped = False

    async def stream(self, call: ProviderCall) -> AsyncGenerator[str | Reply]:  # noqa: ARG002
        self.started.set()
        try:
            await asyncio.sleep(60)
            yield ""
        finally:
            self.stopped = True

    async def close(self) -> None: ...


async def test_the_time_for_an_answer_is_limited(kit: Kit) -> None:
    provider = Hanging()
    events = await ask(kit.deps(FakeWorld(), provider=provider, limits=Limits(total=0.05)))
    assert names(events) == "start places done"
    assert provider.stopped


async def test_a_visitor_who_leaves_stops_the_model(kit: Kit) -> None:
    provider = Hanging()
    stream = encode(answer(kit.deps(FakeWorld(), provider=provider), QUESTION), keep_alive=0.01)
    assert await anext(stream) == ": keep-alive\n\n"
    await provider.started.wait()

    await stream.aclose()

    assert provider.stopped
    (whole,) = [s for s in kit.spans.get_finished_spans() if s.name == "answer"]
    assert (whole.attributes or {})["travelamulet.ending"] == "abandoned"


async def test_a_server_that_cancels_again_and_again_stops_the_model(kit: Kit) -> None:
    """Starlette runs a response in a cancel scope, and that cancels every await anew."""
    provider = Hanging()

    async def respond() -> None:
        async for _ in encode(answer(kit.deps(FakeWorld(), provider=provider), QUESTION)):
            pass

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(respond)
        await provider.started.wait()
        tasks.cancel_scope.cancel()

    for _ in range(50):
        if provider.stopped:
            break
        await asyncio.sleep(0.01)
    assert provider.stopped


async def test_a_bug_ends_the_stream_with_an_error() -> None:
    async def broken() -> AsyncGenerator[Event]:
        yield Event("start", {"mode": "written"})
        raise RuntimeError("a bug")

    text = "".join([part async for part in encode(broken())])
    assert text.endswith('event: error\ndata: {"code": "internal"}\n\n')


async def test_a_line_break_cannot_forge_an_event() -> None:
    encoded = Event("lead", {"text": "a\n\nevent: done\ndata: {}"}).encode()
    assert encoded.count("\n\n") == 1
    assert encoded.count("\nevent:") == 0
