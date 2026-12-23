import io

import pytest
from opentelemetry.sdk.metrics.export import ConsoleMetricExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travelamulet_ai import telemetry
from travelamulet_ai.settings import Settings


@pytest.fixture
def exporters(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the exporters' addresses and keep what they send in memory."""
    endpoints: list[str] = []

    def span_exporter(endpoint: str) -> InMemorySpanExporter:
        endpoints.append(endpoint)
        return InMemorySpanExporter()

    def metric_exporter(endpoint: str) -> ConsoleMetricExporter:
        endpoints.append(endpoint)
        return ConsoleMetricExporter(out=io.StringIO())

    monkeypatch.setattr(telemetry, "OTLPSpanExporter", span_exporter)
    monkeypatch.setattr(telemetry, "OTLPMetricExporter", metric_exporter)
    return endpoints


@pytest.mark.parametrize("value", [None, ""])
def test_no_endpoint_builds_no_exporter(
    monkeypatch: pytest.MonkeyPatch, exporters: list[str], value: str | None
) -> None:
    if value is not None:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", value)

    telemetry.build_telemetry(Settings()).shutdown()

    assert exporters == []


def test_endpoint_gets_the_signal_paths(
    monkeypatch: pytest.MonkeyPatch, exporters: list[str]
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.example:4318/")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "renamed")

    built = telemetry.build_telemetry(Settings())
    built.shutdown()

    assert exporters == [
        "http://collector.example:4318/v1/traces",
        "http://collector.example:4318/v1/metrics",
    ]
    assert built.tracer_provider.resource.attributes["service.name"] == "renamed"
