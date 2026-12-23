"""Spans and metrics of model calls, named after OpenTelemetry's GenAI conventions (v0.1.0 of
open-telemetry/semantic-conventions-genai). Names of our own start with `travelamulet.`"""

import time
from collections.abc import Iterable

from opentelemetry.metrics import CallbackOptions, MeterProvider, Observation
from opentelemetry.trace import SpanKind, Status, StatusCode, TracerProvider

from travelamulet_ai.llm.breaker import Breaker
from travelamulet_ai.llm.types import Completion, Request, Unavailable

SCOPE = "travelamulet_ai.llm"
SECONDS = [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60]


class Observer:
    def __init__(
        self,
        tracer_provider: TracerProvider,
        meter_provider: MeterProvider,
        provider: str,
        model: str,
        breaker: Breaker,
    ) -> None:
        self.tracer = tracer_provider.get_tracer(SCOPE)
        # The only labels, with a handful of values each. Prompts and ids belong on spans.
        self.labels = {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": provider,
            "gen_ai.request.model": model,
        }
        meter = meter_provider.get_meter(SCOPE)
        self.duration = meter.create_histogram(
            "gen_ai.client.inference.duration",
            "s",
            "Time of a model call, its retries included",
            explicit_bucket_boundaries_advisory=SECONDS,
        )
        self.first_chunk = meter.create_histogram(
            "gen_ai.client.inference.time_to_first_chunk",
            "s",
            "Time until the first text",
            explicit_bucket_boundaries_advisory=SECONDS,
        )
        self.input_tokens = meter.create_counter(
            "gen_ai.client.inference.usage.input_tokens", "{token}", "Tokens read, cached included"
        )
        self.output_tokens = meter.create_counter(
            "gen_ai.client.inference.usage.output_tokens",
            "{token}",
            "Tokens written, reasoning included",
        )
        self.cost = meter.create_counter("travelamulet.model.cost", "{USD}", "Cost of model calls")
        self.structured = meter.create_counter(
            "travelamulet.model.structured_outputs",
            "{output}",
            "Structured outputs that were valid, valid after a repair, or invalid",
        )

        def breaker_state(_: CallbackOptions) -> Iterable[Observation]:
            labels = {k: v for k, v in self.labels.items() if k != "gen_ai.operation.name"}
            yield Observation(int(breaker.state), labels)

        meter.create_observable_gauge(
            "travelamulet.model.breaker.state",
            [breaker_state],
            description="0 closed, 1 half-open, 2 open",
        )

    def start(
        self, request: Request, operation: str, max_output_tokens: int, *, output_type: str
    ) -> "CallObservation":
        return CallObservation(self, request, operation, max_output_tokens, output_type)


class CallObservation:
    """One logical call, from the caller's request to its result."""

    def __init__(
        self,
        observer: Observer,
        request: Request,
        operation: str,
        max_output_tokens: int,
        output_type: str,
    ) -> None:
        self._observer = observer
        self._labels = observer.labels | {"travelamulet.model.operation": operation}
        self._started = time.perf_counter()
        self._first_chunk: float | None = None
        self.attempts = 0
        # Not made the current span: a generator can be resumed in another context.
        self._span = observer.tracer.start_span(
            f"chat {observer.labels['gen_ai.request.model']}",
            kind=SpanKind.CLIENT,
            attributes=self._labels
            | {
                "gen_ai.request.stream": True,
                "gen_ai.output.type": output_type,
                "gen_ai.request.max_tokens": max_output_tokens,
                "gen_ai.prompt.name": request.prompt.name,
                "gen_ai.prompt.version": request.prompt.version,
            },
        )

    def text_arrived(self) -> None:
        if self._first_chunk is None:
            self._first_chunk = time.perf_counter() - self._started

    def finish(self, result: Completion | Unavailable | None, detail: str = "") -> None:
        """None means the caller stopped listening before there was a result."""
        observer, span = self._observer, self._span
        seconds = time.perf_counter() - self._started
        outcome = "ok" if isinstance(result, Completion) else "cancelled"
        labels = self._labels
        if isinstance(result, Unavailable):
            outcome = result.reason
            labels = labels | {"error.type": outcome}
            span.set_status(Status(StatusCode.ERROR, detail or outcome))
            span.set_attribute("error.type", outcome)
        labels = labels | {"travelamulet.outcome": outcome}
        span.set_attribute("travelamulet.outcome", outcome)
        span.set_attribute("travelamulet.model.attempts", self.attempts)

        observer.duration.record(seconds, labels)
        if self._first_chunk is not None:
            observer.first_chunk.record(self._first_chunk, labels)
            span.set_attribute("gen_ai.response.time_to_first_chunk", self._first_chunk)
        span.end()

    def used(self, completion: Completion) -> None:
        """The provider reported what a reply took, whatever becomes of that reply."""
        usage = completion.usage
        self._span.set_attributes(
            {
                "gen_ai.response.model": completion.model,
                "gen_ai.response.finish_reasons": [completion.finish_reason],
                "gen_ai.usage.input_tokens": usage.input_tokens,
                "gen_ai.usage.cache_read.input_tokens": usage.cached_input_tokens,
                "gen_ai.usage.cache_write.input_tokens": usage.cache_write_tokens,
                "gen_ai.usage.output_tokens": usage.output_tokens,
                "gen_ai.usage.reasoning.output_tokens": usage.reasoning_tokens,
                "travelamulet.model.cost_usd": completion.cost_usd,
            }
        )
        labels = self._labels | {"gen_ai.token.modality": "text"}
        if usage.input_tokens:
            self._observer.input_tokens.add(usage.input_tokens, labels)
        if usage.output_tokens:
            self._observer.output_tokens.add(usage.output_tokens, labels)
        if completion.cost_usd:
            self._observer.cost.add(completion.cost_usd, self._labels)
