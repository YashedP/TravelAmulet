import io
import json
import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travelamulet_ai.app import create_app
from travelamulet_ai.logs import setup_logging
from travelamulet_ai.settings import Settings
from travelamulet_ai.telemetry import Telemetry

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{TRACE_ID}-00f067aa0ba902b7-01"


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def metrics() -> InMemoryMetricReader:
    return InMemoryMetricReader()


@pytest.fixture
def logs() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
def client(
    spans: InMemorySpanExporter,
    metrics: InMemoryMetricReader,
    logs: io.StringIO,
) -> Iterator[TestClient]:
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(spans))
    telemetry = Telemetry(tracer_provider, MeterProvider(metric_readers=[metrics]))

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    settings = Settings(app_version="abc123")
    setup_logging(settings, logs)

    with TestClient(create_app(settings, telemetry)) as client:
        yield client

    root.handlers[:] = handlers
    root.setLevel(level)


def request_lines(output: str) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in output.splitlines()]
    return [line for line in lines if line["msg"] == "http request"]


def test_hello_names_the_service_and_version(client: TestClient) -> None:
    response = client.get("/v1/hello")

    assert response.status_code == 200
    assert response.json() == {"name": "travelamulet-ai", "version": "abc123"}


@pytest.mark.parametrize("path", ["/healthz", "/readyz"])
def test_probes_answer_without_a_trace_or_log_line(
    client: TestClient,
    spans: InMemorySpanExporter,
    logs: io.StringIO,
    path: str,
) -> None:
    response = client.get(path)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert spans.get_finished_spans() == ()
    assert "server starting" in logs.getvalue()
    assert request_lines(logs.getvalue()) == []


def test_a_request_continues_the_callers_trace(
    client: TestClient,
    spans: InMemorySpanExporter,
    metrics: InMemoryMetricReader,
    logs: io.StringIO,
) -> None:
    client.get("/v1/hello", headers={"traceparent": TRACEPARENT})

    (span,) = spans.get_finished_spans()
    assert span.name == "GET /v1/hello"
    assert f"{span.context.trace_id:032x}" == TRACE_ID

    (line,) = request_lines(logs.getvalue())
    assert line["trace_id"] == TRACE_ID
    assert line["span_id"] == f"{span.context.span_id:016x}"
    assert (line["service"], line["env"]) == ("travelamulet-ai", "development")
    assert (line["method"], line["path"], line["status"]) == ("GET", "/v1/hello", 200)

    data = metrics.get_metrics_data()
    names = {m.name for r in data.resource_metrics for s in r.scope_metrics for m in s.metrics}
    assert any(name.endswith("duration") for name in names)
