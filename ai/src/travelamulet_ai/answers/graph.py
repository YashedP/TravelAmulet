"""The steps from a question to an answer, as a graph with fixed paths.

    read -> search -> check -> select -> gather -> publish -> write -> finish

`docs/answering.md` has the diagram and the reasons. Two rules shape it: the tools and their
arguments come from the question and from search, before any passage is read, and every step that
fails leads to an ending that the page can show.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol, TypedDict, cast

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from opentelemetry.trace import Span
from psycopg_pool import PoolTimeout
from pydantic import BaseModel

from travelamulet_ai.answers import events
from travelamulet_ai.answers.events import Claim, Event, Fallback, Passage, Versions
from travelamulet_ai.answers.evidence import (
    MAX_PLACES,
    Candidate,
    Selection,
    WrittenClaims,
    limits_text,
    message_text,
    needs_text,
    places_text,
    question_text,
)
from travelamulet_ai.answers.observe import AnswerObserver
from travelamulet_ai.answers.reading import (
    QuestionRead,
    Reading,
    Refusal,
    finish_reading,
    phrases,
    read_with_rules,
)
from travelamulet_ai.answers.verify import (
    best_sentence,
)
from travelamulet_ai.answers.writing import (
    REFUSED,
    advisory_claims,
    advisory_level,
    advisory_passage,
    candidate_of,
    corrected,
    drop_suspicious,
    lead_events,
    not_checked,
    unmatched_names,
    verify_claims,
    weather_fits,
)
from travelamulet_ai.llm import (
    ModelClient,
    Prompt,
    Request,
    Structured,
    ToolCall,
    Unavailable,
    User,
    load_prompt,
)
from travelamulet_ai.regions import Regions
from travelamulet_ai.search.engine import (
    Budget,
    IndexNotReadyError,
    Query,
    Result,
    Version,
)
from travelamulet_ai.search.filters import Filters, UnknownRegionError

logger = logging.getLogger(__name__)

READ = load_prompt("read_question", 1)
SELECT = load_prompt("select_places", 1)
WRITE = load_prompt("write_claims", 1)
PROMPT_VERSION = "+".join(
    f"{name}-{prompt.version}"
    for name, prompt in (("read", READ), ("select", SELECT), ("write", WRITE))
)

# The kinds that have a page. A route or a topic can be found by search and not shown.
KINDS = ("country", "region", "city", "district", "park")
CANDIDATES = 10
THIN = 3  # Fewer places than this is worth a second, wider search.
CLIMATE_CANDIDATES = 8  # Each new place costs 40 of 10,000 free calls a day.
PASSAGES_EACH = 3
PASSAGES_FOR_WRITING = 5
# With less than this for a question with several needs, a table looks like an answer and is none.
MIN_CLAIMS = 2

DO_NOT_TRAVEL = 4
RECONSIDER_TRAVEL = 3


class Searcher(Protocol):
    async def search(self, query: Query) -> Result: ...


class ToolRunner(Protocol):
    async def run(self, call: ToolCall) -> str: ...


@dataclass(frozen=True, slots=True)
class Defences:
    """Switched off only by the attack tests, to measure what each one is worth."""

    scan: bool = True  # Leave out passages that speak to a model.
    frame: bool = True  # Mark passages as data, so that they cannot pretend to be anything else.
    verify: bool = True  # Check every claim against its quote.


@dataclass(frozen=True, slots=True)
class Limits:
    """In seconds. The whole has to end before the Go API gives up after 90."""

    total: float = 80
    search: float = 5
    stages: Budget = field(default_factory=Budget)  # Inside a search.
    tools: float = 6


@dataclass(frozen=True, slots=True)
class Deps:
    """What the steps work with. The same for every question."""

    search: Searcher
    tools: ToolRunner
    model: ModelClient
    model_name: str | None  # None when no model is configured.
    regions: Callable[[], Awaitable[Regions]]
    index_version: Callable[[], Awaitable[int | None]]
    observe: AnswerObserver
    limits: Limits = Limits()
    defences: Defences = Defences()


@dataclass(frozen=True, slots=True)
class Context:
    deps: Deps
    question: str
    write: bool
    deadline: float  # On time.monotonic().
    candidates: bool = False  # Whether the caller knows the event `candidates`.


class State(TypedDict, total=False):
    reading: Reading
    fallback: Fallback | None  # Set when there will be no written text.
    late: bool  # `start` said "written" before the model failed.
    index_version: int | None
    left_out: list[str]  # Stages that the search went on without.
    candidates: list[Candidate]
    widened: list[tuple[str, str]]  # Regions with almost nothing inside, and what was searched.
    refusal: Refusal
    suggested_question: str | None
    failure: events.FailureCode
    published: bool
    claims: list[Claim]
    written: int
    problems: dict[str, int]


class SearchFailedError(Exception):
    def __init__(self, code: events.FailureCode) -> None:
        super().__init__(code)
        self.code: events.FailureCode = code


# --- The steps ---------------------------------------------------------------------------------


async def read(state: State, context: Context, emit: "Emit", span: Span) -> State:  # noqa: ARG001
    """Turn the question into limits and needs, with the model or without."""
    deps = context.deps
    regions = await _regions(deps)
    reading = read_with_rules(context.question, regions)
    fallback: Fallback | None = None
    if not context.write:
        fallback = Fallback(reason=None)
    elif deps.model_name is None:
        fallback = Fallback()
    elif reading.refusal != "too_vague":  # For that no model is needed.
        reply = await _ask(context, READ, question_text(context.question), QuestionRead, first=True)
        if isinstance(reply, Unavailable):
            fallback = _fallback(reply)
        else:
            reading = finish_reading(context.question, reply, regions)
    shown = phrases(context.question, reading.needs) if reading.needs else []
    emit(events.start(fallback, reading.month, shown, reading.needs))
    span.set_attributes(
        {
            "travelamulet.reader": reading.reader,
            "travelamulet.limits.regions": len(reading.region_in),
            "travelamulet.limits.excluded_regions": len(reading.region_not_in),
            "travelamulet.limits.months": len(reading.months),
            "travelamulet.needs": len(reading.needs),
        }
    )
    update: State = {"reading": reading, "fallback": fallback}
    if reading.refusal:
        update |= {
            "refusal": reading.refusal,
            "index_version": await deps.index_version(),
        }
    return update


async def search(state: State, context: Context, emit: "Emit", span: Span) -> State:  # noqa: ARG001
    """Find places inside the limits. Too few are searched for once more, one region wider."""
    reading = state["reading"]
    text = reading.search_text or context.question
    result = await _search(context, text, reading.region_in, reading.region_not_in)
    widened: list[tuple[str, str]] = []
    if len(result.places) < THIN and reading.region_in and state["fallback"] is None:
        # Only a written answer can say that it looked further than it was asked to.
        regions = await _regions(context.deps)
        wider = {title: regions.widen(title) for title in reading.region_in}
        widened = [(small, wide) for small, wide in wider.items() if wide]
        if widened:
            inside = tuple(dict.fromkeys(wide or small for small, wide in wider.items()))
            more = await _search(context, text, inside, reading.region_not_in)
            known = {place.id for place in result.places}
            result = replace(
                result,
                places=[*result.places, *(p for p in more.places if p.id not in known)],
                left_out=result.left_out | more.left_out,
            )
    dropped = 0
    candidates = []
    for place in result.places[:CANDIDATES]:
        candidate = candidate_of(place)
        if context.deps.defences.scan:
            dropped += drop_suspicious(candidate)
        if candidate.passages:
            candidates.append(candidate)
    span.set_attributes(
        {
            "travelamulet.candidates": len(candidates),
            "travelamulet.search.widened": bool(widened),
            "travelamulet.passages.suspicious": dropped,
        }
    )
    context.deps.observe.suspicious(dropped)
    update: State = {
        "candidates": candidates,
        "widened": widened,
        "index_version": result.index.id if result.index else None,
        "left_out": sorted(result.left_out),
    }
    if not candidates:
        update["refusal"] = "not_in_guide"
    elif names := unmatched_names(reading, candidates):
        regions = await _regions(context.deps)
        update["refusal"] = "unknown_place"
        update["suggested_question"] = corrected(context.question, names, regions)
    return update


async def check(state: State, context: Context, emit: "Emit", span: Span) -> State:  # noqa: ARG001
    """Ask the tools about the limits that numbers can decide, and drop what breaks them.

    The question decides which tools run, and search decides for which places. No model does, and
    this happens before a model has read any passage.
    """
    reading, candidates = state["reading"], state["candidates"]
    wants_climate = bool(reading.months) and (reading.temperature is not None or reading.dry)
    calls = []
    if wants_climate:
        calls += [
            _run_tool(context, "get_climate", {"place_id": c.id, "month": None}, c)
            for c in candidates[:CLIMATE_CANDIDATES]
        ]
    if reading.safety:
        calls += [
            _run_tool(context, "get_travel_advisory", {"place_id": c.id}, c) for c in candidates
        ]
    if not calls:
        return {}
    await asyncio.gather(*calls)
    kept: list[Candidate] = []
    demoted: list[Candidate] = []
    dropped = 0
    for candidate in candidates:
        weather = weather_fits(reading, candidate.climate)
        level = advisory_level(candidate.advisory)
        if (weather is False and candidate.kind not in ("country", "region")) or (
            reading.safety and level == DO_NOT_TRAVEL
        ):
            dropped += 1
        elif weather is False or (reading.safety and level == RECONSIDER_TRAVEL):
            # One town's climate does not speak for a whole country, so it only loses its rank.
            candidate.fits = False
            demoted.append(candidate)
        else:
            kept.append(candidate)
    span.set_attributes(
        {
            "travelamulet.tools.calls": len(calls),
            "travelamulet.candidates.dropped": dropped,
            "travelamulet.candidates.demoted": len(demoted),
        }
    )
    if not kept and not demoted:
        return {"candidates": [], "refusal": "limits_not_met"}
    return {"candidates": [*kept, *demoted]}


async def select(state: State, context: Context, emit: "Emit", span: Span) -> State:
    """Let the model choose places, or say that none answers the question. It has no tools."""
    candidates, reading = state["candidates"], state["reading"]
    if context.candidates:
        # The model takes many seconds. What search found is worth reading meanwhile.
        emit(Event("candidates", _shown(context.question, candidates[:MAX_PLACES])))
    # Without numbers on the passages, or a small model returns those for the places'.
    text, _ = places_text(
        candidates, characters=700, each=2, framed=context.deps.defences.frame, numbers=False
    )
    message = message_text(context.question, "limits", limits_text(reading), text)
    reply = await _ask(context, SELECT, message, Selection)
    if isinstance(reply, Unavailable):
        return {"fallback": _fallback(reply), "late": True}
    best = [n for n in dict.fromkeys(reply.best) if 1 <= n <= len(candidates)][:MAX_PLACES]
    span.set_attribute("travelamulet.places.selected", len(best) if reply.answerable else 0)
    if not reply.answerable or not best:
        return {"refusal": reading.doubt or "not_in_guide"}
    return {"candidates": [candidates[n - 1] for n in best]}


async def gather(state: State, context: Context, emit: "Emit", span: Span) -> State:  # noqa: ARG001
    """Look in the chosen places for each need. The first search favours the loudest words."""
    candidates, needs = state["candidates"], state["reading"].needs
    regions = await _regions(context.deps)
    wanted = [need for need in needs if need.kind != "weather"]
    if len(needs) < 2 or not wanted:
        return {}
    titles = tuple(c.title for c in candidates)
    results = await asyncio.gather(
        *(
            _search(
                context,
                need.words or need.label,
                titles,
                (),
                Version.HYBRID,
                places=20,
                passages=1,
            )
            for need in wanted
        ),
        return_exceptions=True,
    )
    added = 0
    for result in results:
        if isinstance(result, BaseException):
            if not isinstance(result, SearchFailedError):
                raise result
            continue  # The passages of the first search are still there.
        for candidate in candidates:
            own = next((p for p in result.places if p.id == candidate.id), None)
            # A country's own article may say nothing, and one of its towns does.
            below = own or next(
                (p for p in result.places if regions.is_inside(p.title, candidate.title)), None
            )
            if below is None:
                continue
            known = {p.id for p in candidate.shown}
            new = [p for p in candidate_of(below).passages[:1] if p.id not in known]
            if new and len(candidate.shown) < PASSAGES_FOR_WRITING:
                candidate.extra += new
                added += 1
    if context.deps.defences.scan:
        for candidate in candidates:
            added -= drop_suspicious(candidate)
    span.set_attribute("travelamulet.passages.added", added)
    return {"candidates": [c for c in candidates if c.passages]}


async def publish(state: State, context: Context, emit: "Emit", span: Span) -> State:
    """Send the places and every passage that a claim may name later."""
    candidates = state["candidates"][:MAX_PLACES]
    reading = state["reading"]
    if state["fallback"] is None and any(need.kind == "safety" for need in reading.needs):
        await asyncio.gather(
            *(
                _run_tool(context, "get_travel_advisory", {"place_id": c.id}, c)
                for c in candidates
                if c.advisory is None
            )
        )
    emit(Event("places", _shown(context.question, candidates)))
    fallback = state["fallback"]
    if fallback and state.get("late"):
        emit(Event("mode", fallback.data()))
    span.set_attribute("travelamulet.places", len(candidates))
    return {"candidates": candidates, "published": True}


def _shown(question: str, candidates: Sequence[Candidate]) -> dict[str, Any]:
    """Places and passages as the page gets them, each match with the sentence closest to the
    question."""
    passages: dict[str, Passage] = {}
    places = []
    for candidate in candidates:
        matches = []
        for passage in candidate.passages:
            found = best_sentence(question, passage.text)
            matches.append(events.cite(passage.id, found) if found else {"passage_id": passage.id})
        places.append({"place_id": candidate.id, "matches": matches})
        passages |= {p.id: p for p in candidate.shown}
        if advisory := advisory_passage(candidate):
            passages.setdefault(advisory.id, advisory)
    return {"places": places, "passages": [p.data() for p in passages.values()]}


async def write(state: State, context: Context, emit: "Emit", span: Span) -> State:
    """Let the model fill the table, and keep only what its quotes carry."""
    candidates, reading = state["candidates"], state["reading"]
    defences = context.deps.defences
    text, numbered = places_text(
        candidates, characters=2500, each=PASSAGES_FOR_WRITING, framed=defences.frame
    )
    message = message_text(context.question, "needs", needs_text(reading.needs), text)
    reply = await _ask(context, WRITE, message, WrittenClaims)
    if isinstance(reply, Unavailable):
        fallback = _fallback(reply)
        emit(Event("mode", fallback.data()))
        return {"fallback": fallback, "late": True, "claims": []}

    claims, problems = verify_claims(reply, candidates, numbered, reading, check=defences.verify)
    # Saying something twice is no false claim, so it counts on neither side.
    written = len(reply.claims) - problems.pop("repeated", 0)
    context.deps.observe.claims(written, len(claims), problems)
    span.set_attributes(
        {
            "travelamulet.claims.written": written,
            "travelamulet.claims.verified": len(claims),
            "travelamulet.claims.verified_share": len(claims) / written if written else 0.0,
            "travelamulet.places.with_claims": len({c.place_id for c in claims}),
        }
        | {f"travelamulet.claims.dropped.{name}": count for name, count in problems.items()}
    )
    enough = min(MIN_CLAIMS, len(reading.needs))
    if len(claims) < enough:
        # The places are on the page already. The last event says that no text follows, and why.
        update: State = {"refusal": "not_supported", "claims": []}
    else:
        claims = [*claims, *advisory_claims(candidates, reading)]
        order = {c.id: rank for rank, c in enumerate(candidates)}
        claims.sort(key=lambda c: (order[c.place_id], c.kind == "caution"))
        for event in lead_events(context.question, claims, {c.id: c.title for c in candidates}):
            emit(event)
        for found in claims:
            emit(events.claim(found))
        update = {"claims": claims}
    return update | {"written": written, "problems": problems}


async def finish(state: State, context: Context, emit: "Emit", span: Span) -> State:
    """Send the last event."""
    if failure := state.get("failure"):
        emit(events.error(failure))
        return {}
    reading, refusal = state["reading"], state.get("refusal")
    fallback = state["fallback"]
    with_model = fallback is None
    versions = Versions(
        PROMPT_VERSION if with_model else None,
        context.deps.model_name if with_model else None,
        state.get("index_version"),
    )
    outcome: Literal["answered", "no_information"] = (
        "no_information" if refusal or not state.get("published") else "answered"
    )
    if outcome == "no_information":
        refusal = refusal or "not_in_guide"
        note = REFUSED[refusal]
    else:
        note = not_checked(reading, state["candidates"], state.get("widened", []))
    suggested = state.get("suggested_question")
    emit(events.done(outcome, versions, note, refusal, suggested, state.get("left_out", [])))
    span.set_attribute("travelamulet.outcome", outcome)
    return {}


# --- Calls to the outside ------------------------------------------------------------------------


async def _regions(deps: Deps) -> Regions:
    try:
        return await deps.regions()
    except (psycopg.Error, PoolTimeout, TimeoutError) as error:
        raise SearchFailedError("search_unavailable") from error


async def _search(
    context: Context,
    text: str,
    inside: Sequence[str],
    outside: Sequence[str],
    version: Version = Version.HYBRID_RERANK,
    places: int = CANDIDATES,
    passages: int = PASSAGES_EACH,
) -> Result:
    query = Query(
        text[:500],
        version,
        Filters(tuple(inside), tuple(outside), KINDS),
        places=places,
        passages_per_place=passages,
        budget=context.deps.limits.stages,
    )
    try:
        async with asyncio.timeout(context.deps.limits.search):
            return await context.deps.search.search(query)
    except (TimeoutError, psycopg.errors.QueryCanceled) as error:
        raise SearchFailedError("timeout") from error
    except (IndexNotReadyError, PoolTimeout, psycopg.Error, UnknownRegionError) as error:
        logger.warning("search failed", extra={"error_type": type(error).__name__})
        raise SearchFailedError("search_unavailable") from error


async def _run_tool(
    context: Context, name: str, arguments: dict[str, Any], candidate: Candidate
) -> None:
    """Keep the tool's answer with the place. A failure is an answer too: it is unknown."""
    call = ToolCall(id=f"{name}-{candidate.id}", name=name, arguments=json.dumps(arguments))
    try:
        async with asyncio.timeout(context.deps.limits.tools):
            answer = json.loads(await context.deps.tools.run(call))
    except TimeoutError:
        answer = {"status": "unavailable", "reason": "timeout"}
    if name == "get_climate":
        candidate.climate = answer
    else:
        candidate.advisory = answer


async def _ask[T: BaseModel](
    context: Context, prompt: Prompt, text: str, output: type[T], *, first: bool = False
) -> T | Unavailable:
    """One structured call without tools, inside what is left of the time for the answer."""
    left = context.deadline - time.monotonic()
    request = Request(prompt, [User(text)], starts_answer=first)
    try:
        async with asyncio.timeout(max(left, 0)):
            reply = await context.deps.model.structured(request, output)
    except TimeoutError:
        return Unavailable("timeout")
    return reply.value if isinstance(reply, Structured) else reply


def _fallback(unavailable: Unavailable) -> Fallback:
    if unavailable.reason == "budget_exhausted":
        return Fallback("daily_limit", unavailable.resets_at)
    return Fallback()


# --- The graph -----------------------------------------------------------------------------------

type Emit = Callable[[Event], None]
type Step = Callable[[State, Context, Emit, Span], Awaitable[State]]


def _node(step: Step) -> Callable[[State, Runtime[Context]], Awaitable[State]]:
    """Run a step in its span, and turn a failed search into the answer's ending."""

    async def run(state: State, runtime: Runtime[Context]) -> State:
        context = runtime.context
        with context.deps.observe.step(step.__name__) as span:
            try:
                return await step(state, context, runtime.stream_writer, span)
            except SearchFailedError as error:
                span.set_attribute("error.type", error.code)
                return {"failure": error.code}

    run.__name__ = step.__name__
    return run


def _after_read(state: State) -> str:
    return "finish" if state.get("refusal") or state.get("failure") else "search"


def _after_search(state: State) -> str:
    return "finish" if state.get("refusal") or state.get("failure") else "check"


def _after_check(state: State) -> str:
    if state.get("refusal") or state.get("failure"):
        return "finish"
    return "publish" if state["fallback"] else "select"


def _after_select(state: State) -> str:
    if state.get("refusal") or state.get("failure"):
        return "finish"
    return "publish" if state["fallback"] else "gather"


def _after_publish(state: State) -> str:
    return "finish" if state["fallback"] or state.get("failure") else "write"


def build_graph() -> Any:
    graph = StateGraph(State, context_schema=Context)
    for step in (read, search, check, select, gather, publish, write, finish):
        graph.add_node(step.__name__, cast(Any, _node(step)))
    graph.add_edge(START, "read")
    graph.add_conditional_edges("read", _after_read, ["search", "finish"])
    graph.add_conditional_edges("search", _after_search, ["check", "finish"])
    graph.add_conditional_edges("check", _after_check, ["select", "publish", "finish"])
    graph.add_conditional_edges("select", _after_select, ["gather", "publish", "finish"])
    graph.add_edge("gather", "publish")
    graph.add_conditional_edges("publish", _after_publish, ["write", "finish"])
    graph.add_edge("write", "finish")
    graph.add_edge("finish", END)
    return graph.compile()


GRAPH = build_graph()
MAX_STEPS = 10  # There are eight, and no way back.


async def answer(
    deps: Deps, question: str, *, write: bool = True, candidates: bool = False
) -> AsyncGenerator[Event]:
    """Yield the events of one answer. Closing the generator stops what is running."""
    context = Context(deps, question, write, time.monotonic() + deps.limits.total, candidates)
    with deps.observe.answer(deps.model_name if write else None, PROMPT_VERSION) as seen:
        stream = GRAPH.astream(
            {},
            context=context,
            stream_mode="custom",
            config={"recursion_limit": MAX_STEPS},
        )
        async with aclosing(stream) as found:
            async for event in found:
                seen(event)
                yield event
