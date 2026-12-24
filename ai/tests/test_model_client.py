"""The safeguards around every provider, with the scripted one."""

import asyncio
from collections.abc import Callable
from contextlib import aclosing
from datetime import UTC, date, datetime

import psycopg
import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, Field

from travelamulet_ai.daily_usage import Connect, DailyUsage, connector
from travelamulet_ai.llm import (
    Completion,
    ModelClient,
    ModelSettings,
    Request,
    Structured,
    ToolCall,
    ToolOutput,
    Unavailable,
    User,
    load_prompt,
)
from travelamulet_ai.llm.breaker import Breaker, BreakerState
from travelamulet_ai.llm.budget import ANSWERS, COST, Budget, Prices
from travelamulet_ai.llm.fake import FakeProvider, Scripted
from travelamulet_ai.llm.provider import ProviderError
from travelamulet_ai.llm.types import Usage, strict_schema

pytestmark = pytest.mark.anyio

QUESTION = "my question about a surprise trip"
REQUEST = Request(load_prompt("model_check", 1), [User(QUESTION)])
PRICES = {"price_input": 2, "price_cached_input": 0.1, "price_output": 10}
PAID = {
    "provider": "openai", "model": "m", "openai_api_key": "test", "database_url": "x", **PRICES
}  # fmt: skip

OUTAGE = ProviderError("provider_error", retryable=True, may_be_billed=False)
CUT = ProviderError("stream_cut", retryable=True, may_be_billed=True)


class Wish(BaseModel):
    month: int = Field(ge=1, le=12)
    note: str | None = None


class Harness:
    """A client with a clock that only moves when the client sleeps."""

    def __init__(
        self,
        *script: Scripted | str,
        connect: Connect | None = None,
        now: Callable[[], datetime] = lambda: datetime(2026, 12, 23, 22, 0, tzinfo=UTC),
        **settings: object,
    ) -> None:
        self.time = 0.0
        self.sleeps: list[float] = []
        self.spans = InMemorySpanExporter()
        self.reader = InMemoryMetricReader()
        self.provider = FakeProvider(script)
        self.settings = ModelSettings(**settings)
        tracer_provider = TracerProvider()
        tracer_provider.add_span_processor(SimpleSpanProcessor(self.spans))

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.time += seconds

        usage = DailyUsage(connect) if connect else None
        self.client = ModelClient(
            self.provider,
            self.settings,
            Budget(usage, self.settings.daily_answers, self.settings.daily_cost_usd, now),
            tracer_provider,
            MeterProvider(metric_readers=[self.reader]),
            clock=lambda: self.time,
            sleep=sleep,
            jitter=lambda: 1.0,
        )

    @property
    def span(self) -> ReadableSpan:
        return self.spans.get_finished_spans()[-1]

    def points(self) -> dict[str, list]:
        data = self.reader.get_metrics_data()
        return {
            metric.name: list(metric.data.data_points)
            for resource in data.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
        }


async def read(client: ModelClient, request: Request = REQUEST) -> list:
    return [event async for event in client.stream(request)]


async def test_a_reply_streams_and_ends_with_its_completion() -> None:
    harness = Harness(Scripted(["Go to ", "Kalymnos."]))
    *text, completion = await read(harness.client)

    assert text == ["Go to ", "Kalymnos."]
    assert isinstance(completion, Completion)
    assert (completion.text, completion.finish_reason) == ("Go to Kalymnos.", "stop")


async def test_tool_calls_go_back_to_the_caller_who_runs_them() -> None:
    call = ToolCall("call_1", "get_climate", '{"place_id": "wv-1", "month": 3}')
    harness = Harness(Scripted(tool_calls=(call,)), "18°C.")
    first = await harness.client.generate(REQUEST)
    assert isinstance(first, Completion)
    assert (first.finish_reason, first.tool_calls) == ("tool_calls", (call,))

    turns = [*REQUEST.turns, first, ToolOutput("call_1", '{"high_c": 18}')]
    second = await harness.client.generate(Request(REQUEST.prompt, turns, starts_answer=False))
    assert isinstance(second, Completion)
    assert harness.provider.calls[1].turns == turns


async def test_without_a_model_every_call_says_so() -> None:
    client = ModelClient.from_settings(ModelSettings(), None, TracerProvider(), MeterProvider())

    assert not client.available
    assert await client.generate(REQUEST) == Unavailable("no_model")
    assert await client.structured(REQUEST, Wish) == Unavailable("no_model")
    assert await read(client) == [Unavailable("no_model")]
    await client.close()


# Retries and time


async def test_a_failure_is_retried_with_growing_waits() -> None:
    harness = Harness(Scripted(error=OUTAGE), Scripted(error=OUTAGE), "Hello")
    result = await harness.client.generate(REQUEST)

    assert isinstance(result, Completion)
    assert harness.sleeps == [0.5, 1.0]
    assert harness.span.attributes["travelamulet.model.attempts"] == 3


async def test_retries_end() -> None:
    harness = Harness(*[Scripted(error=OUTAGE)] * 3)

    assert await harness.client.generate(REQUEST) == Unavailable("provider_error")
    assert len(harness.provider.calls) == 3


async def test_a_refused_request_is_not_repeated() -> None:
    error = ProviderError("rejected", retryable=False, may_be_billed=False)
    harness = Harness(Scripted(error=error))

    assert await harness.client.generate(REQUEST) == Unavailable("rejected")
    assert len(harness.provider.calls) == 1


async def test_the_provider_says_how_long_to_wait() -> None:
    def limited(seconds: float) -> Scripted:
        return Scripted(
            error=ProviderError(
                "rate_limited", retryable=True, may_be_billed=False, retry_after=seconds
            )
        )

    patient = Harness(limited(7), "Hello")
    assert isinstance(await patient.client.generate(REQUEST), Completion)
    assert patient.sleeps == [7]

    # The visitor would be gone by then.
    late = Harness(limited(60), timeout_seconds=30)
    assert await late.client.generate(REQUEST) == Unavailable("rate_limited")
    assert late.sleeps == []


async def test_a_slow_reply_times_out_once() -> None:
    harness = Harness(Scripted(["late"], delay=5), timeout_seconds=0.02)

    assert await harness.client.generate(REQUEST) == Unavailable("timeout")
    assert len(harness.provider.calls) == 1


async def test_a_slow_reader_is_not_interrupted_by_the_timeout() -> None:
    harness = Harness(Scripted(["a", "b"]), timeout_seconds=0.05)
    events = []
    async for event in harness.client.stream(REQUEST):
        await asyncio.sleep(0.04)  # The caller's own time. The fake clock stands still.
        events.append(event)
    assert events[:2] == ["a", "b"]


async def test_a_stream_cut_before_any_text_starts_again() -> None:
    harness = Harness(Scripted(error=CUT), "Hello")
    text, completion = await read(harness.client)

    assert text == "Hello"
    assert isinstance(completion, Completion)


async def test_a_stream_cut_in_the_middle_ends_without_a_second_version() -> None:
    harness = Harness(Scripted(["Go to "], error=CUT), "Another answer")

    assert await read(harness.client) == ["Go to ", Unavailable("stream_cut")]
    assert len(harness.provider.calls) == 1


async def test_a_cut_reply_nobody_has_seen_starts_again() -> None:
    harness = Harness(Scripted(["Go to "], error=CUT), "Kalymnos")
    result = await harness.client.generate(REQUEST)

    assert isinstance(result, Completion)
    assert result.text == "Kalymnos"


# Structured output


async def test_structured_output_is_validated() -> None:
    harness = Harness('{"month": 2, "note": null}')
    result = await harness.client.structured(REQUEST, Wish)

    assert isinstance(result, Structured)
    assert (result.value, result.repaired) == (Wish(month=2), False)


@pytest.mark.parametrize("bad", ["{", "no JSON", '{"month": 13, "note": null}', "[]", ""])
async def test_output_that_does_not_fit_is_repaired_once(bad: str) -> None:
    harness = Harness(bad, '{"month": 2, "note": null}')
    result = await harness.client.structured(REQUEST, Wish)

    assert isinstance(result, Structured)
    assert (result.value, result.repaired) == (Wish(month=2), True)
    *_, reply, repair = harness.provider.calls[1].turns
    assert reply.text == bad
    assert "did not fit the schema" in repair.text


async def test_output_that_never_fits_is_not_an_answer() -> None:
    harness = Harness("{", '{"month": 0}', '{"month": 2, "note": null}')

    assert await harness.client.structured(REQUEST, Wish) == Unavailable("invalid_output")
    assert len(harness.provider.calls) == 2
    (point,) = harness.points()["travelamulet.model.structured_outputs"]
    assert point.attributes["travelamulet.outcome"] == "invalid_output"


async def test_cut_off_and_refused_output_is_not_repaired() -> None:
    cut_off = Harness(Scripted(['{"month": 2'], finish_reason="length"))
    assert await cut_off.client.structured(REQUEST, Wish) == Unavailable("truncated")

    refused = Harness(Scripted(refused=True))
    assert await refused.client.structured(REQUEST, Wish) == Unavailable("refused")


def test_strict_schemas_close_every_object_and_require_every_field() -> None:
    class Trip(BaseModel):
        default: str = "x"
        wishes: list[Wish]

    schema = strict_schema(Trip)
    assert schema["required"] == ["default", "wishes"]
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["Wish"]["required"] == ["month", "note"]
    assert "default" not in schema["$defs"]["Wish"]["properties"]["note"]


# Breaker


async def test_repeated_failures_open_the_breaker_and_a_probe_closes_it() -> None:
    failing = [Scripted(error=OUTAGE)] * 3
    harness = Harness(*failing, "Back", "Still here", breaker_failures=2, max_retries=0)
    client = harness.client

    async def ask() -> Completion | Unavailable:
        return await client.generate(REQUEST)

    def state() -> int:
        (point,) = harness.points()["travelamulet.model.breaker.state"]
        assert "gen_ai.request.model" in point.attributes
        return point.value

    assert state() == 0
    assert await ask() == await ask() == Unavailable("provider_error")
    assert (state(), client.available) == (2, False)
    assert await ask() == Unavailable("breaker_open")
    assert len(harness.provider.calls) == 2

    harness.time += 30
    assert (state(), client.available) == (1, True)
    assert await ask() == Unavailable("provider_error")  # The probe fails: open again.
    assert state() == 2

    harness.time += 30
    assert isinstance(await ask(), Completion)
    assert state() == 0
    assert isinstance(await ask(), Completion)


def test_only_one_probe_runs_at_a_time_and_a_lost_one_is_replaced() -> None:
    now = 0.0
    breaker = Breaker(1, 30, lambda: now)
    breaker.try_acquire().failed()
    now = 30.0

    probe = breaker.try_acquire()
    assert probe is not None
    assert breaker.try_acquire() is None
    probe.abandoned()  # The visitor left.
    assert breaker.state is BreakerState.HALF_OPEN
    breaker.try_acquire().succeeded()
    assert breaker.state is BreakerState.CLOSED


def test_an_attempt_from_before_the_opening_changes_nothing() -> None:
    breaker = Breaker(1, 30, lambda: 0.0)
    early, failing = breaker.try_acquire(), breaker.try_acquire()
    failing.failed()
    early.succeeded()
    assert breaker.state is BreakerState.OPEN


async def test_a_visitors_strange_question_does_not_open_the_breaker() -> None:
    error = ProviderError("rejected", retryable=False, may_be_billed=False, about_provider=False)
    harness = Harness(*[Scripted(error=error)] * 5, "Hello", breaker_failures=2)
    for _ in range(5):
        assert await harness.client.generate(REQUEST) == Unavailable("rejected")
    assert isinstance(await harness.client.generate(REQUEST), Completion)


async def test_the_breaker_stops_retries_too() -> None:
    harness = Harness(*[Scripted(error=OUTAGE)] * 2, breaker_failures=2, max_retries=5)

    assert await harness.client.generate(REQUEST) == Unavailable("breaker_open")
    assert len(harness.provider.calls) == 2


# Budget


def used(database: psycopg.Connection) -> dict[str, int]:
    return dict(database.execute("SELECT meter, amount FROM daily_usage").fetchall())


def test_costs_follow_the_price_list() -> None:
    prices = Prices.of(ModelSettings(**PAID))
    usage = Usage(1000, cached_input_tokens=600, cache_write_tokens=100, output_tokens=50)
    # 300 x $2 + 600 x $0.10 + 100 x $2.50 + 50 x $10, per million.
    assert prices.cost_nano_usd(usage) == 1_410_000
    assert Prices.of(ModelSettings(provider="local", model="m", **PRICES)) == Prices()


async def test_the_real_cost_replaces_the_reserved_one(
    connect: Connect, database: psycopg.Connection
) -> None:
    harness = Harness("Hello", connect=connect, **PAID)
    result = await harness.client.generate(REQUEST)

    assert isinstance(result, Completion)
    # 100 tokens in and 20 out.
    assert result.cost_usd == pytest.approx(0.0004)
    assert used(database) == {ANSWERS: 1, COST: 400_000}
    assert harness.span.attributes["travelamulet.model.cost_usd"] == pytest.approx(0.0004)
    (cost,) = harness.points()["travelamulet.model.cost"]
    assert cost.value == pytest.approx(0.0004)


async def test_the_daily_number_of_answers_holds_under_concurrency(
    connect: Connect, database: psycopg.Connection
) -> None:
    # Two copies of the service, each with its own client.
    copies = [
        Harness(*["Hello"] * 20, connect=connect, daily_answers=7, daily_cost_usd=100)
        for _ in range(2)
    ]
    results = await asyncio.gather(
        *(copies[n % 2].client.generate(REQUEST) for n in range(24)),
    )

    exhausted = [r for r in results if isinstance(r, Unavailable)]
    assert len(results) - len(exhausted) == 7
    assert set(exhausted) == {
        Unavailable("budget_exhausted", resets_at=datetime(2026, 12, 24, tzinfo=UTC))
    }
    assert sum(len(copy.provider.calls) for copy in copies) == 7
    assert used(database)[ANSWERS] == 7


async def test_the_daily_cost_holds_under_concurrency(connect: Connect) -> None:
    usage = DailyUsage(connect)
    day = date(2026, 12, 23)
    taken = await asyncio.gather(
        *(usage.take(day, {COST: (30, 100), ANSWERS: (1, 50)}) for _ in range(20))
    )

    assert sorted(taken, key=str) == [None] * 3 + [COST] * 17
    # What was refused took nothing from the other meter either.
    assert await usage.used(day) == {COST: 90, ANSWERS: 3}


async def test_a_call_that_could_pass_the_limit_is_not_sent(connect: Connect) -> None:
    harness = Harness("Hello", connect=connect, **PAID | {"daily_cost_usd": 0.0001})
    result = await harness.client.generate(REQUEST)

    assert isinstance(result, Unavailable)
    assert result.reason == "budget_exhausted"
    assert harness.provider.calls == []


async def test_later_calls_of_an_answer_only_cost_money(
    connect: Connect, database: psycopg.Connection
) -> None:
    harness = Harness("One", "Two", connect=connect, daily_answers=1)
    await harness.client.generate(REQUEST)
    later = Request(REQUEST.prompt, REQUEST.turns, starts_answer=False)

    assert isinstance(await harness.client.generate(later), Completion)
    assert used(database)[ANSWERS] == 1


async def test_failures_give_back_the_answer_and_keep_money_that_may_be_spent(
    connect: Connect, database: psycopg.Connection
) -> None:
    free = Harness(Scripted(error=OUTAGE), connect=connect, max_retries=0, **PAID)
    await free.client.generate(REQUEST)
    assert used(database) == {ANSWERS: 0, COST: 0}

    cut = Harness(Scripted(["Go"], error=CUT), connect=connect, max_retries=0, **PAID)
    await cut.client.generate(REQUEST)
    after = used(database)
    assert after[ANSWERS] == 0
    # At least the 2,000 output tokens the reply was allowed to have.
    assert after[COST] > 2000 * 10 * 1000


async def test_a_new_day_starts_at_zero(connect: Connect) -> None:
    now = datetime(2026, 12, 23, 23, 59, tzinfo=UTC)
    harness = Harness("One", "Two", connect=connect, daily_answers=1, now=lambda: now)
    assert isinstance(await harness.client.generate(REQUEST), Completion)
    assert isinstance(await harness.client.generate(REQUEST), Unavailable)
    now = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
    assert isinstance(await harness.client.generate(REQUEST), Completion)


async def test_without_its_counter_the_model_is_not_asked() -> None:
    harness = Harness("Hello", connect=connector(""))

    assert await harness.client.generate(REQUEST) == Unavailable("budget_unknown")
    assert harness.provider.calls == []


async def test_a_visitor_who_leaves_frees_the_probe_and_keeps_the_reservation(
    connect: Connect, database: psycopg.Connection
) -> None:
    harness = Harness(Scripted(["a", "b"]), "Hello", connect=connect, **PAID)
    async with aclosing(harness.client.stream(REQUEST)) as events:
        assert await anext(events) == "a"

    assert harness.span.attributes["travelamulet.outcome"] == "cancelled"
    assert used(database)[COST] > 0
    assert isinstance(await harness.client.generate(REQUEST), Completion)


# Telemetry and privacy


async def test_spans_and_metrics_describe_the_call_without_its_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    harness = Harness(Scripted(["My reply"]), Scripted(error=CUT), max_retries=0)
    await read(harness.client)
    await read(harness.client)

    ok, failed = harness.spans.get_finished_spans()
    assert ok.name == "chat fake-model"
    expected = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "fake",
        "gen_ai.request.model": "fake-model",
        "gen_ai.prompt.name": "model_check",
        "gen_ai.prompt.version": REQUEST.prompt.version,
        "gen_ai.usage.input_tokens": 100,
        "gen_ai.usage.output_tokens": 20,
        "gen_ai.response.finish_reasons": ("stop",),
        "travelamulet.outcome": "ok",
    }
    assert expected.items() <= dict(ok.attributes).items()
    assert failed.attributes["error.type"] == "stream_cut"
    assert not failed.status.is_ok

    points = harness.points()
    assert {
        "gen_ai.client.inference.duration",
        "gen_ai.client.inference.time_to_first_chunk",
        "gen_ai.client.inference.usage.input_tokens",
        "gen_ai.client.inference.usage.output_tokens",
    } <= points.keys()
    labels = {key for series in points.values() for point in series for key in point.attributes}
    assert labels == {
        "error.type",
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.token.modality",
        "travelamulet.model.operation",
        "travelamulet.outcome",
    }

    logged = caplog.text + "".join(str(vars(record)) for record in caplog.records)
    for text in (QUESTION, "My reply", REQUEST.prompt.text):
        assert text not in logged
        assert text not in str([dict(span.attributes) for span in (ok, failed)])


async def test_words_are_logged_only_on_request(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    await Harness("My reply", debug_content=True).client.generate(REQUEST)

    (record,) = [r for r in caplog.records if r.message == "model content"]
    assert QUESTION in str(record.turns)
    assert "My reply" in record.reply
    with pytest.raises(ValueError, match="local use only"):
        ModelSettings(debug_content=True, app_env="production")


def test_a_prompts_version_changes_with_its_text() -> None:
    prompt = load_prompt("model_check", 1)
    number, digest = prompt.version.split("-")
    assert (number, len(digest)) == ("1", 8)
    assert prompt.version != load_prompt("repair_output", 1).version


@pytest.mark.parametrize("missing", ["openai_api_key", "price_output", "database_url", "model"])
def test_openai_does_not_start_without_what_limits_it(missing: str) -> None:
    empty = 0 if missing == "price_output" else ""
    with pytest.raises(ValueError, match=r"needs|required"):
        ModelSettings(**PAID | {missing: empty})
    assert "test" not in repr(ModelSettings(**PAID))
