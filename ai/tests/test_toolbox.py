"""The tools as the model and the website's API see them."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from travelamulet_ai.app import create_app
from travelamulet_ai.llm import ToolCall
from travelamulet_ai.settings import Settings
from travelamulet_ai.telemetry import Telemetry, build_telemetry
from travelamulet_ai.tools import Toolbox
from travelamulet_ai.tools.advisory import Advisory, AdvisoryResult
from travelamulet_ai.tools.climate import MESSAGES, Climate, ClimateResult
from travelamulet_ai.tools.routes import tools_router

pytestmark = pytest.mark.anyio

NOW = "2026-12-23T12:00:00Z"
CLIMATE = ClimateResult(
    status="ok",
    climate=Climate.model_validate(
        {
            "place_id": "wv-2",
            "place": "Greece",
            "at": "Athens",
            "spot_place_id": "wv-5",
            "months": [
                {"month": m, "high_c": m, "low_c": 0, "high_f": 40, "low_f": 32, "wet_days": 3}
                for m in range(1, 13)
            ],
            "first_year": 2021,
            "last_year": 2025,
            "fetched_at": NOW,
        }
    ),
)
ADVISORY = AdvisoryResult(
    status="ok",
    advisory=Advisory.model_validate(
        {
            "country": "Greece",
            "level": 1,
            "label": "Exercise Normal Precautions",
            "reason": None,
            "summary": "\n".join(["A line of the summary."] * 200),
            "url": "https://travel.state.gov/x",
            "issued_at": NOW,
            "checked_at": NOW,
            "age_hours": 1,
            "stale": False,
        }
    ),
)


class Stub:
    def __init__(self, result: ClimateResult | AdvisoryResult) -> None:
        self.result = result
        self.asked: list[str] = []

    async def get(self, place_id: str) -> ClimateResult | AdvisoryResult:
        self.asked.append(place_id)
        return self.result


def unknown(reason: str) -> ClimateResult:
    return ClimateResult(status="unavailable", reason=reason, message=MESSAGES[reason])


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def toolbox(spans: InMemorySpanExporter) -> Toolbox:
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(spans))
    return Toolbox(Stub(CLIMATE), Stub(ADVISORY), tracer_provider, MeterProvider())


def test_definitions_are_strict_schemas(toolbox: Toolbox) -> None:
    climate, advisory = toolbox.definitions

    assert (climate.name, advisory.name) == ("get_climate", "get_travel_advisory")
    for definition in (climate, advisory):
        assert definition.parameters["additionalProperties"] is False
        assert definition.parameters["required"] == list(definition.parameters["properties"])


async def test_the_model_gets_the_month_it_asked_for(
    toolbox: Toolbox, spans: InMemorySpanExporter
) -> None:
    call = ToolCall("c1", "get_climate", '{"place_id": "wv-2", "month": 10}')
    output = json.loads(await toolbox.run(call))

    assert (output["status"], output["place"], output["at"]) == ("ok", "Greece", "Athens")
    assert [m["month"] for m in output["months"]] == [10]
    (span,) = spans.get_finished_spans()
    assert span.name == "execute_tool get_climate"
    assert "wv-2" not in str(dict(span.attributes))

    whole_year = ToolCall("c2", "get_climate", '{"place_id": "wv-2", "month": null}')
    assert len(json.loads(await toolbox.run(whole_year))["months"]) == 12


async def test_the_model_gets_a_shortened_advisory(toolbox: Toolbox) -> None:
    call = ToolCall("c1", "get_travel_advisory", '{"place_id": "wv-2"}')
    output = json.loads(await toolbox.run(call))

    assert (output["level"], output["summary_is_shortened"]) == (1, True)
    assert output["summary"].endswith("A line of the summary.")
    assert len(output["summary"]) <= 1500


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("get_climate", "{"),
        ("get_climate", "{}"),
        ("get_climate", '{"place_id": "wv-2", "month": 13}'),
        ("get_climate", '{"place_id": "wv-2", "month": 1, "url": "http://x"}'),
        ("delete_everything", "{}"),
    ],
)
async def test_a_wrong_call_is_answered_and_not_run(
    toolbox: Toolbox, name: str, arguments: str
) -> None:
    output = json.loads(await toolbox.run(ToolCall("c1", name, arguments)))

    assert (output["status"], bool(output["message"])) == ("error", True)
    assert toolbox.climate.asked == []


async def test_a_failed_tool_tells_the_model_that_it_does_not_know(toolbox: Toolbox) -> None:
    toolbox.climate.result = unknown("source_unavailable")
    call = ToolCall("c1", "get_climate", '{"place_id": "wv-2", "month": 1}')
    output = json.loads(await toolbox.run(call))

    assert output == {
        "status": "unavailable",
        "reason": "source_unavailable",
        "message": MESSAGES["source_unavailable"],
    }


def test_the_endpoints(toolbox: Toolbox) -> None:
    app = FastAPI()
    app.include_router(tools_router(toolbox))
    client = TestClient(app)

    response = client.get("/v1/places/wv-2/climate")
    assert response.status_code == 200
    assert response.json()["climate"]["at"] == "Athens"
    response = client.get("/v1/places/wv-2/advisory")
    assert response.json()["advisory"]["level"] == 1

    for reason, status in (
        ("unknown_place", 404),
        ("no_location", 200),
        ("pending", 202),
        ("daily_limit", 202),
        ("source_limit", 503),
        ("storage_unavailable", 503),
    ):
        toolbox.climate.result = unknown(reason)
        response = client.get("/v1/places/wv-2/climate")
        assert (response.status_code, response.json()["reason"]) == (status, reason)
        assert response.json()["climate"] is None
        assert ("retry-after" in response.headers) == (status == 503)


def test_the_service_starts_without_a_database() -> None:
    telemetry: Telemetry = build_telemetry(Settings())
    with TestClient(create_app(Settings(), telemetry)) as client:
        assert client.get("/readyz").status_code == 200
        response = client.get("/v1/places/wv-2/advisory")
        assert (response.status_code, response.json()["reason"]) == (503, "storage_unavailable")
