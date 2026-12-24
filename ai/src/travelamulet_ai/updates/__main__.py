"""Run the worker: python -m travelamulet_ai.updates"""

import logging
import signal
from pathlib import Path

import psycopg
from confluent_kafka import Consumer, Producer
from opentelemetry import trace
from pgvector.psycopg import register_vector
from pydantic import Field

from travelamulet_ai.embedding import (
    DEFAULT_MODEL,
    MODELS,
    Embedder,
    OnnxEmbedder,
    load_vocabulary,
    token_counter,
)
from travelamulet_ai.logs import setup_logging
from travelamulet_ai.models import folder_of
from travelamulet_ai.settings import Settings
from travelamulet_ai.telemetry import build_telemetry
from travelamulet_ai.updates.apply import Applied, apply_page
from travelamulet_ai.updates.deliveries import Deliveries
from travelamulet_ai.updates.outbox import WORKER_GROUP
from travelamulet_ai.updates.worker import Worker

logger = logging.getLogger(__name__)


class WorkerSettings(Settings):
    service_name: str = Field(default="travelamulet-worker", validation_alias="OTEL_SERVICE_NAME")
    kafka_brokers: str = Field(default="localhost:9092")
    model_threads: int = Field(default=2, ge=1, le=64)


class Models:
    """The models of this machine, each loaded when it is first needed."""

    def __init__(self, models_dir: str, threads: int) -> None:
        self._models_dir = models_dir
        self._threads = threads
        self._loaded: dict[str, Embedder | None] = {}

    def find(self, name: str) -> Embedder | None:
        if name not in self._loaded:
            self._loaded[name] = self._load(name)
        return self._loaded[name]

    def _load(self, name: str) -> Embedder | None:
        path = folder_of(self._models_dir, name)
        if name not in MODELS or (path and not path.is_dir()):
            logger.error("an index version needs a model that is not here", extra={"model": name})
            return None
        return OnnxEmbedder(MODELS[name], path=path, threads=self._threads)

    def vocabulary(self) -> str:
        """The image has the tokenizer beside the model; elsewhere it is a download."""
        folder = folder_of(self._models_dir, DEFAULT_MODEL)
        return Path(folder / "tokenizer.json").read_text() if folder else load_vocabulary()


class Pages:
    """Applies pages over one connection, and opens a new one after a failure."""

    def __init__(self, database_url: str, models: Models) -> None:
        self._database_url = database_url
        self._models = models
        self._count_tokens = token_counter(models.vocabulary())
        self._connection: psycopg.Connection | None = None

    def apply(self, page_id: int, recompute: bool) -> Applied:
        if self._connection is None or self._connection.closed:
            self._connection = psycopg.connect(
                self._database_url, autocommit=True, connect_timeout=5
            )
            # Once for each connection. Each call makes new classes that are never freed: called for
            # every page, it cost 20 KB a page.
            register_vector(self._connection)
        try:
            return apply_page(
                self._connection,
                page_id,
                self._models.find,
                self._count_tokens,
                recompute=recompute,
            )
        except psycopg.Error:
            self._connection.close()
            raise


def main() -> None:
    settings = WorkerSettings()
    setup_logging(settings)
    telemetry = build_telemetry(settings)
    trace.set_tracer_provider(telemetry.tracer_provider)

    kafka = {"bootstrap.servers": settings.kafka_brokers, "client.id": settings.service_name}
    consumer = Consumer(
        kafka
        | {
            "group.id": WORKER_GROUP,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
            # A worker that dies without a word keeps its partitions this long. The default of 45 s
            # was most of the recovery time in the failure test.
            "session.timeout.ms": 20_000,
            "heartbeat.interval.ms": 5_000,
            # Between two polls lies one page. A long one takes seconds; an outage can take longer,
            # and then the group moves on without us and we join again.
            "max.poll.interval.ms": 600_000,
            # Messages are small. The default would hold up to 64 MB of them.
            "queued.max.messages.kbytes": 1024,
            "queued.min.messages": 100,
        },
        logger=logger,
    )
    # Idempotence implies "all". It is written down because a dead letter that only one broker had
    # would be lost with that broker.
    producer = Producer(kafka | {"enable.idempotence": True, "acks": "all"}, logger=logger)

    models = Models(settings.models_dir, settings.model_threads)
    deliveries = Deliveries(settings.database_url)
    worker = Worker(
        consumer,
        producer,
        Pages(settings.database_url, models).apply,
        deliveries,
        telemetry.tracer_provider.get_tracer("travelamulet_ai"),
        telemetry.meter_provider.get_meter("travelamulet_ai"),
    )
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: worker.stop())

    logger.info("worker started")
    try:
        worker.run()
    finally:
        deliveries.close()
        telemetry.shutdown()


if __name__ == "__main__":
    main()
