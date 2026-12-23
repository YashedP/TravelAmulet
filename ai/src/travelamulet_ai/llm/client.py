"""Call the model safely: deadline, retries, breaker, budget, and telemetry around a provider."""

import asyncio
import logging
import random
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import replace
from typing import Literal

from opentelemetry.metrics import MeterProvider
from opentelemetry.trace import TracerProvider
from pydantic import BaseModel, ValidationError

from travelamulet_ai.daily_usage import DailyUsage, connector
from travelamulet_ai.llm.breaker import Breaker, BreakerState
from travelamulet_ai.llm.budget import NANO, Budget, Prices
from travelamulet_ai.llm.observe import CallObservation, Observer
from travelamulet_ai.llm.prompts import load_prompt
from travelamulet_ai.llm.provider import Provider, ProviderCall, ProviderError, Reply
from travelamulet_ai.llm.settings import ModelSettings
from travelamulet_ai.llm.types import (
    Completion,
    Request,
    Structured,
    Unavailable,
    User,
    strict_schema,
)

logger = logging.getLogger(__name__)

RETRY_BASE_SECONDS = 0.5
RETRY_MAX_SECONDS = 8

type Operation = Literal["generate", "stream", "structured"]


class _Stopped(Exception):  # noqa: N818 - it ends a call, it does not report a bug.
    def __init__(self, result: Unavailable, detail: str = "") -> None:
        super().__init__(detail or result.reason)
        self.result = result
        self.detail = detail


class ModelClient:
    """No method raises for anything a provider does. The answer to every failure is an
    `Unavailable`, and the caller then shows search results without written text."""

    def __init__(
        self,
        provider: Provider | None,
        settings: ModelSettings,
        budget: Budget,
        tracer_provider: TracerProvider,
        meter_provider: MeterProvider,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._provider = provider
        self._settings = settings
        self._budget = budget
        self._prices = Prices.of(settings)
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter
        self._breaker = Breaker(settings.breaker_failures, settings.breaker_open_seconds, clock)
        if provider is not None:
            self._observer = Observer(
                tracer_provider, meter_provider, provider.name, provider.model, self._breaker
            )

    @classmethod
    def from_settings(
        cls, settings: ModelSettings, tracer_provider: TracerProvider, meter_provider: MeterProvider
    ) -> "ModelClient":
        provider = None
        if settings.provider != "none":
            # The SDK takes half a second and 40 MB, which the provider `none` does not need.
            from travelamulet_ai.llm.responses import ResponsesProvider

            provider = ResponsesProvider(settings)
        url = settings.database_url.get_secret_value()
        usage = DailyUsage(connector(url)) if url else None
        budget = Budget(usage, settings.daily_answers, settings.daily_cost_usd)
        return cls(provider, settings, budget, tracer_provider, meter_provider)

    @property
    def available(self) -> bool:
        """Whether a call would reach a model now. A hint for the page, not a promise."""
        return self._provider is not None and self._breaker.state is not BreakerState.OPEN

    async def close(self) -> None:
        if self._provider is not None:
            await self._provider.close()

    async def generate(self, request: Request) -> Completion | Unavailable:
        """Return the whole reply: text, tool calls, or both. Look at `finish_reason`."""
        return await self._collect(request, "generate", None, self._deadline())

    async def stream(self, request: Request) -> AsyncGenerator[str | Completion | Unavailable]:
        """Yield text as it is written, and at the end one Completion or Unavailable.

        An Unavailable after some text means that text is not finished and should not be kept.
        Close the generator (`contextlib.aclosing`) when the visitor leaves.
        """
        async with aclosing(self._run(request, "stream", None, self._deadline())) as events:
            async for event in events:
                yield event

    async def structured[T: BaseModel](
        self, request: Request, output: type[T]
    ) -> Structured[T] | Unavailable:
        """Return a validated `output`. A reply that does not fit gets one chance to be repaired."""
        schema = (output.__name__, strict_schema(output))
        deadline = self._deadline()
        for repair in (False, True):
            result = await self._collect(request, "structured", schema, deadline)
            if isinstance(result, Unavailable):
                return result
            if result.finish_reason == "length":
                return self._count_structured(Unavailable("truncated"))
            if result.finish_reason == "content_filter":
                return self._count_structured(Unavailable("refused"))
            try:
                value = output.model_validate_json(result.text)
            except ValidationError as error:
                request = _ask_for_repair(request, result, error)
            else:
                return self._count_structured(Structured(value, result, repaired=repair))
        return self._count_structured(Unavailable("invalid_output"))

    def _count_structured[R: Structured | Unavailable](self, result: R) -> R:
        if isinstance(result, Unavailable):
            outcome = result.reason
        else:
            outcome = "repaired" if result.repaired else "valid"
        self._observer.structured.add(1, self._observer.labels | {"travelamulet.outcome": outcome})
        return result

    def _deadline(self) -> float:
        return self._clock() + self._settings.timeout_seconds

    async def _collect(
        self,
        request: Request,
        operation: Operation,
        schema: tuple[str, dict] | None,
        deadline: float,
    ) -> Completion | Unavailable:
        async with aclosing(self._run(request, operation, schema, deadline)) as events:
            async for event in events:
                if not isinstance(event, str):
                    return event
        raise AssertionError("a call ended without a result")

    async def _run(
        self,
        request: Request,
        operation: Operation,
        schema: tuple[str, dict] | None,
        deadline: float,
    ) -> AsyncGenerator[str | Completion | Unavailable]:
        """One logical call. It always ends with one Completion or Unavailable."""
        if self._provider is None:
            yield Unavailable("no_model")
            return

        call = ProviderCall(
            instructions=request.prompt.text,
            turns=request.turns,
            tools=request.tools,
            max_output_tokens=request.max_output_tokens or self._settings.max_output_tokens,
            schema=schema,
        )
        observation = self._observer.start(
            request, operation, call.max_output_tokens, output_type="json" if schema else "text"
        )
        result: Completion | Unavailable | None = None
        detail = ""
        try:
            async with aclosing(
                self._attempts(self._provider, request, operation, call, deadline, observation)
            ) as events:
                async for event in events:
                    if isinstance(event, Completion):
                        result = event
                        self._log_content(call, event)
                    yield event
        except _Stopped as stopped:
            result, detail = stopped.result, stopped.detail
            logger.warning(
                "model call failed", extra={"reason": stopped.result.reason, "detail": detail}
            )
            yield result
        finally:
            observation.finish(result, detail)

    async def _attempts(
        self,
        provider: Provider,
        request: Request,
        operation: Operation,
        call: ProviderCall,
        deadline: float,
        observation: CallObservation,
    ) -> AsyncGenerator[str | Completion]:
        """Try until a reply is complete, or raise _Stopped."""
        while True:
            shown = False
            try:
                async with aclosing(
                    self._attempt(provider, request, call, deadline, observation)
                ) as events:
                    async for event in events:
                        yield event
                        shown = shown or operation == "stream"
                return
            except ProviderError as error:
                stopped = _Stopped(Unavailable(error.reason), str(error))
                # Text the visitor has read cannot be taken back and written differently.
                if (
                    not error.retryable
                    or shown
                    or observation.attempts > self._settings.max_retries
                ):
                    raise stopped from error
                wait = self._backoff(observation.attempts, error.retry_after)
                if self._clock() + wait >= deadline:
                    raise stopped from error
            await self._sleep(wait)

    async def _attempt(
        self,
        provider: Provider,
        request: Request,
        call: ProviderCall,
        deadline: float,
        observation: CallObservation,
    ) -> AsyncGenerator[str | Completion]:
        """Ask the provider once, inside the breaker and the budget."""
        permission = self._breaker.try_acquire()
        if permission is None:
            raise _Stopped(Unavailable("breaker_open"))
        try:
            worst_case = self._prices.worst_case_nano_usd(
                call.size_in_bytes(), call.max_output_tokens
            )
            reservation = await self._budget.reserve(
                worst_case, starts_answer=request.starts_answer
            )
            if isinstance(reservation, Unavailable):
                raise _Stopped(reservation)

            observation.attempts += 1
            try:
                async with aclosing(provider.stream(call)) as events:
                    while not isinstance(event := await self._next(events, deadline), Reply):
                        observation.text_arrived()
                        yield event
            except ProviderError as error:
                if error.about_provider:
                    permission.failed()
                cost = None if error.may_be_billed else 0
                await self._budget.settle(reservation, cost, answered=False)
                raise

            permission.succeeded()
            cost = self._prices.cost_nano_usd(event.completion.usage)
            await self._budget.settle(reservation, cost, answered=True)
            completion = replace(event.completion, cost_usd=cost / NANO)
            observation.used(completion)
            if event.refused:
                raise _Stopped(Unavailable("refused"))
            yield completion
        finally:
            permission.abandoned()

    async def _next(self, events: AsyncGenerator[str | Reply], deadline: float) -> str | Reply:
        # The timeout is around each wait and not around the whole stream: between two events the
        # code of the caller runs, and a timeout must not go off in there.
        try:
            async with asyncio.timeout(max(deadline - self._clock(), 0)):
                return await anext(events)
        except TimeoutError as error:
            raise ProviderError("timeout", retryable=False, may_be_billed=True) from error
        except StopAsyncIteration as error:
            raise ProviderError("stream_cut", retryable=True, may_be_billed=True) from error

    def _backoff(self, attempts: int, retry_after: float | None) -> float:
        # Anywhere between zero and the ceiling, so that callers which failed together do not come
        # back together.
        ceiling = min(RETRY_BASE_SECONDS * 2 ** (attempts - 1), RETRY_MAX_SECONDS)
        return max(ceiling * self._jitter(), retry_after or 0)

    def _log_content(self, call: ProviderCall, completion: Completion) -> None:
        if self._settings.debug_content:
            logger.info(
                "model content",
                extra={"turns": [repr(turn) for turn in call.turns], "reply": repr(completion)},
            )


def _ask_for_repair(request: Request, reply: Completion, error: ValidationError) -> Request:
    problems = "\n".join(
        f"- {'.'.join(map(str, e['loc'])) or 'reply'}: {e['msg']}" for e in error.errors()[:10]
    )
    text = load_prompt("repair_output", 1).text.format(errors=problems)
    return replace(request, turns=[*request.turns, reply, User(text)], starts_answer=False)
