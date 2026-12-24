"""One trace for each answer, and the numbers behind the dashboard. Never a question or an id in
a label."""

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

from opentelemetry.metrics import MeterProvider
from opentelemetry.trace import Span, Status, StatusCode, TracerProvider

from travelamulet_ai.answers.events import Event

SCOPE = "travelamulet_ai.answers"
_SECONDS = (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 12, 20, 30, 45, 60, 90)


class AnswerObserver:
    def __init__(self, tracer_provider: TracerProvider, meter_provider: MeterProvider) -> None:
        self._tracer = tracer_provider.get_tracer(SCOPE)
        meter = meter_provider.get_meter(SCOPE)
        self._duration = meter.create_histogram(
            "travelamulet.answer.duration",
            "s",
            "Time from the question to the last event",
            explicit_bucket_boundaries_advisory=_SECONDS,
        )
        self._places_after = meter.create_histogram(
            "travelamulet.answer.time_to_places",
            "s",
            "Time from the question to the places",
            explicit_bucket_boundaries_advisory=_SECONDS,
        )
        self._candidates_after = meter.create_histogram(
            "travelamulet.answer.time_to_candidates",
            "s",
            "Time from the question to the places that the model has yet to choose from",
            explicit_bucket_boundaries_advisory=_SECONDS,
        )
        self._step = meter.create_histogram(
            "travelamulet.answer.step.duration",
            "s",
            "Time of one step of an answer",
            explicit_bucket_boundaries_advisory=_SECONDS,
        )
        self._claims = meter.create_counter(
            "travelamulet.answer.claims",
            "{claim}",
            "Claims a model wrote, by what became of them: verified, or why they were dropped",
        )
        self._share = meter.create_histogram(
            "travelamulet.answer.claims.verified_share",
            "1",
            "The part of an answer's claims that passed the citation check",
            explicit_bucket_boundaries_advisory=(0, 0.1, 0.25, 0.5, 0.6, 0.7, 0.8, 0.9, 0.99, 1),
        )
        self._suspicious = meter.create_counter(
            "travelamulet.answer.suspicious_passages",
            "{passage}",
            "Passages left out because they speak to a language model",
        )

    @contextmanager
    def answer(self, model: str | None, prompts: str) -> Iterator[Callable[[Event], None]]:
        """The span of one answer. Call what it yields with every event."""
        started = time.perf_counter()
        ending = "abandoned"  # Unless the last event comes, the visitor left.
        mode, reason, decline = "none", "", ""

        with self._tracer.start_as_current_span("answer") as span:
            if model:
                span.set_attributes(
                    {"gen_ai.request.model": model, "travelamulet.prompt.version": prompts}
                )

            def seen(event: Event) -> None:
                nonlocal ending, mode, reason, decline
                data = event.data
                if event.name in ("start", "mode"):
                    mode, reason = data["mode"], data["reason"] or ""
                elif event.name == "candidates":
                    self._candidates_after.record(time.perf_counter() - started)
                    span.add_event("candidates sent")
                elif event.name == "places":
                    self._places_after.record(time.perf_counter() - started, {"mode": mode})
                    span.set_attribute("travelamulet.places", len(data["places"]))
                    span.add_event("places sent")
                elif event.name == "done":
                    decline = data["decline_reason"] or ""
                    ending = "declined" if data["outcome"] == "no_information" else mode
                    span.set_attribute("travelamulet.search.left_out", data["left_out"])
                    index = data["versions"]["index_version"]
                    if index is not None:
                        span.set_attribute("travelamulet.index.version", index)
                elif event.name == "error":
                    ending = "error"
                    span.set_status(Status(StatusCode.ERROR, data["code"]))

            try:
                yield seen
            finally:
                labels = {
                    "travelamulet.ending": ending,
                    "travelamulet.fallback.reason": reason,
                    "travelamulet.decline.reason": decline,
                }
                span.set_attributes(labels)
                self._duration.record(time.perf_counter() - started, labels)

    @contextmanager
    def step(self, name: str) -> Iterator[Span]:
        started = time.perf_counter()
        with self._tracer.start_as_current_span(f"answer {name}") as span:
            try:
                yield span
            finally:
                self._step.record(time.perf_counter() - started, {"travelamulet.answer.step": name})

    def claims(self, written: int, verified: int, problems: Mapping[str, int]) -> None:
        self._claims.add(verified, {"travelamulet.claim.result": "verified"})
        for problem, count in problems.items():
            self._claims.add(count, {"travelamulet.claim.result": problem})
        if written:
            self._share.record(verified / written)

    def suspicious(self, passages: int) -> None:
        if passages:
            self._suspicious.add(passages)
