"""Consume embedding requests: one page at a time, committed after its transaction.

A crash in between brings the request again, and doing it again changes nothing.
"""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import asdict
from threading import Event
from typing import Any, Protocol

import psycopg
from confluent_kafka import KafkaError, KafkaException
from google.protobuf.message import DecodeError
from opentelemetry import propagate, trace
from opentelemetry.metrics import Meter
from opentelemetry.trace import SpanKind, StatusCode, Tracer

from travelamulet_ai.generated.travelamulet.events.v1.events_pb2 import (
    DeadLetter,
    EmbeddingRequest,
)
from travelamulet_ai.updates.apply import Applied, ModelMissingError
from travelamulet_ai.updates.outbox import DEAD_LETTERS, EMBEDDING_REQUESTS, headers

ATTEMPTS = 3
# This many workers may die with a message. The next one sets it aside without touching the page.
CRASHES = 3
FIRST_WAIT = 2.0
LONGEST_WAIT = 60.0
MAX_ERROR_TEXT = 1000
REASONS = {
    EmbeddingRequest.REASON_PAGE_CHANGED: "page_changed",
    EmbeddingRequest.REASON_BACKFILL: "backfill",
    EmbeddingRequest.REASON_RECOMPUTE: "recompute",
}
# Not the page's fault: trying the next page would fail the same way.
OUTAGES = (psycopg.OperationalError, psycopg.InterfaceError, KafkaException, ModelMissingError)

# PostgreSQL's class for "this row is too large". psycopg counts it among the outages.
ROW_TOO_LARGE = "54"

logger = logging.getLogger(__name__)


class WorkerDiedError(Exception):
    """Workers died with this message and could not say why."""


class Record(Protocol):
    """What this reads of a confluent_kafka.Message."""

    def error(self) -> KafkaError | None: ...
    def topic(self) -> str: ...
    def partition(self) -> int: ...
    def offset(self) -> int: ...
    def key(self) -> bytes | None: ...
    def value(self) -> bytes | None: ...
    def headers(self) -> list[tuple[str, bytes]] | None: ...


# Brings one page up to date: its id, and whether to compute every vector again.
Apply = Callable[[int, bool], Applied]


class Count(Protocol):
    """How often a message was delivered, kept outside this process: updates/deliveries.py."""

    def begin(self, message: Record) -> int: ...
    def end(self, message: Record) -> None: ...
    def give_back(self, message: Record) -> None: ...


class Worker:
    def __init__(
        self,
        consumer: Any,
        producer: Any,
        apply: Apply,
        deliveries: Count,
        tracer: Tracer,
        meter: Meter,
    ) -> None:
        self._deliveries = deliveries
        self._consumer = consumer
        self._producer = producer
        self._apply = apply
        self._tracer = tracer
        self._stopping = Event()
        self._sleep: Callable[[float], object] = self._stopping.wait
        self._requests = meter.create_counter(
            "travelamulet.worker.requests", description="Embedding requests handled"
        )
        self._duration = meter.create_histogram(
            "travelamulet.worker.duration",
            unit="s",
            description="Time to handle an embedding request",
            explicit_bucket_boundaries_advisory=[
                0.01,
                0.025,
                0.05,
                0.1,
                0.25,
                0.5,
                1,
                2.5,
                5,
                10,
                30,
                60,
            ],
        )
        self._texts = meter.create_counter(
            "travelamulet.worker.texts_embedded", description="Passages the model read"
        )
        # The Go processes count the same two, with their own stage.
        self._failures = meter.create_counter(
            "travelamulet.pipeline.failures", description="Failed attempts to handle a message"
        )
        self._dead_letters = meter.create_counter(
            "travelamulet.pipeline.dead_letters",
            description="Messages set aside after three attempts",
        )

    def stop(self) -> None:
        """Finish the current page and leave. A signal handler calls this."""
        self._stopping.set()

    def run(self) -> None:
        self._consumer.subscribe([EMBEDDING_REQUESTS])
        try:
            while not self._stopping.is_set():
                record = self._consumer.poll(1.0)
                if record is None:
                    continue
                if error := record.error():
                    logger.warning("read from Kafka failed", extra={"reason": str(error)})
                    continue
                if self.handle(record):
                    # The answer is not waited for. A lost commit only means a repeat.
                    self._consumer.commit(message=record, asynchronous=True)
        finally:
            # Sends the last commits and gives the partitions to the other worker at once.
            self._consumer.close()

    def handle(self, record: Record) -> bool:
        """Bring one page up to date, or set its message aside. False means neither: we stop."""
        carrier = {name: value.decode() for name, value in record.headers() or []}
        started = time.monotonic()
        with self._tracer.start_as_current_span(
            "make searchable", context=propagate.extract(carrier), kind=SpanKind.CONSUMER
        ) as span:
            wait = FIRST_WAIT
            own = 0
            deliveries = self._begin(record)
            if deliveries is None:
                return False
            if deliveries > CRASHES:
                died = WorkerDiedError(f"{CRASHES} workers died while they handled this message")
                span.set_status(StatusCode.ERROR, type(died).__name__)
                return self._end(record, self._set_aside(record, carrier, died, CRASHES))
            while True:
                try:
                    request, applied = self._try(record)
                except Exception as error:
                    outage = is_outage(error)
                    own += not outage
                    reason = "outage" if outage else "message"
                    self._failures.add(1, {"stage": "worker", "reason": reason})
                    logger.warning(
                        "page not updated",
                        extra={"attempt": own, "reason": reason, "cause": describe(error)},
                    )
                    span.record_exception(error)
                    if own == ATTEMPTS:
                        span.set_status(StatusCode.ERROR, type(error).__name__)
                        return self._end(record, self._set_aside(record, carrier, error, ATTEMPTS))
                    self._sleep(wait * random.uniform(0.8, 1.2))  # noqa: S311 - only spreads load.
                    if self._stopping.is_set():
                        return self._end(record, False)
                    wait = min(wait * 2, LONGEST_WAIT)
                else:
                    self._report(request, applied, span, time.monotonic() - started)
                    return self._end(record, True)

    def _begin(self, record: Record) -> int | None:
        """Count this delivery before the page is touched. None means that we stop."""
        wait = FIRST_WAIT
        while True:
            try:
                deliveries = self._deliveries.begin(record)
            except psycopg.Error as error:
                # Never the page's fault, also when the table is not there yet after a deploy.
                logger.warning("delivery not counted", extra={"cause": describe(error)})
                self._sleep(wait * random.uniform(0.8, 1.2))  # noqa: S311 - only spreads load.
                if self._stopping.is_set():
                    return None
                wait = min(wait * 2, LONGEST_WAIT)
            else:
                if deliveries > 1:
                    logger.warning(
                        "message delivered again",
                        extra={"deliveries": deliveries, "offset": record.offset()},
                    )
                return deliveries

    def _end(self, record: Record, handled: bool) -> bool:
        """Forget the count, or take this delivery back when we were told to stop."""
        try:
            if handled:
                self._deliveries.end(record)
            else:
                self._deliveries.give_back(record)
        except psycopg.Error as error:
            # The message only counts once too often if it ever comes again.
            logger.warning("delivery count not cleared", extra={"cause": describe(error)})
        return handled

    def _try(self, record: Record) -> tuple[EmbeddingRequest, Applied]:
        request = EmbeddingRequest()
        request.ParseFromString(record.value() or b"")
        if request.reason not in REASONS or request.page_id <= 0:
            raise DecodeError(f"reason {request.reason} for page {request.page_id}")
        recompute = request.reason == EmbeddingRequest.REASON_RECOMPUTE
        return request, self._apply(request.page_id, recompute)

    def _report(
        self, request: EmbeddingRequest, applied: Applied, span: trace.Span, seconds: float
    ) -> None:
        labels = {"reason": REASONS[request.reason], "outcome": applied.outcome}
        self._requests.add(1, labels)
        self._duration.record(seconds, labels)
        self._texts.add(applied.texts_embedded)
        facts = asdict(applied)
        span.set_attributes({"page.id": request.page_id, **facts})
        # A backfill has thousands of these, and each says the same.
        level = (
            logging.INFO
            if request.reason == EmbeddingRequest.REASON_PAGE_CHANGED
            else logging.DEBUG
        )
        logger.log(
            level,
            "page updated",
            extra={
                "page_id": request.page_id,
                "revision_id": request.revision_id,
                "ms": round(seconds * 1000),
                **facts,
            },
        )

    def _set_aside(
        self, record: Record, carrier: dict[str, str], error: Exception, attempts: int
    ) -> bool:
        letter = DeadLetter(
            topic=record.topic(),
            partition=record.partition(),
            offset=record.offset(),
            key=record.key() or b"",
            value=record.value() or b"",
            error=describe(error),
            attempts=attempts,
            failed_in="worker",
            headers=carrier,
        )
        letter.failed_at.GetCurrentTime()
        wait = FIRST_WAIT
        while not self._stopping.is_set():
            try:
                delivered = self._send(letter)
            except KafkaException as refused:
                # Going on without the letter would lose the message.
                logger.warning("dead letter refused", extra={"cause": describe(refused)})
                self._sleep(wait * random.uniform(0.8, 1.2))  # noqa: S311 - only spreads load.
                wait = min(wait * 2, LONGEST_WAIT)
                continue
            if delivered:
                self._dead_letters.add(1, {"stage": "worker"})
                logger.error(
                    "message set aside",
                    extra={"offset": record.offset(), "cause": letter.error},
                )
            return delivered
        return False

    def _send(self, letter: DeadLetter) -> bool:
        """Send a letter and wait for Kafka's answer. False means that we stop.

        An empty queue is no answer: a message that Kafka refused has left it too.
        """
        answers: list[KafkaError | None] = []
        self._producer.produce(
            DEAD_LETTERS,
            key=letter.key,
            value=letter.SerializeToString(),
            headers=headers(letter),
            on_delivery=lambda error, _: answers.append(error),
        )
        while not answers:
            if self._stopping.is_set():
                return False
            self._producer.flush(1.0)
        if answers[0] is not None:
            raise KafkaException(answers[0])
        return True


def is_outage(error: Exception) -> bool:
    state = getattr(error, "sqlstate", None) or ""
    return isinstance(error, OUTAGES) and not state.startswith(ROW_TOO_LARGE)


def describe(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"[:MAX_ERROR_TEXT]
