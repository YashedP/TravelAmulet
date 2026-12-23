"""The tools as a model sees them: a name, a description, a schema, and text back."""

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opentelemetry.metrics import MeterProvider
from opentelemetry.trace import SpanKind, Status, StatusCode, TracerProvider
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from travelamulet_ai.llm.types import ToolCall, ToolDefinition, strict_schema
from travelamulet_ai.tools.advisory import AdvisoryResult, AdvisoryTool
from travelamulet_ai.tools.climate import ClimateResult, ClimateTool

SCOPE = "travelamulet_ai.tools"
MAX_SUMMARY = 1500  # Characters of an advisory for the model. Mexico's has over 10,000.


class ClimateArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    place_id: str = Field(description='The place\'s id from the search results, such as "wv-19798"')
    month: int | None = Field(
        ge=1, le=12, description="1 for January to 12 for December, or null for the whole year"
    )


class AdvisoryArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    place_id: str = Field(description='The place\'s id from the search results, such as "wv-19798"')


@dataclass(frozen=True, slots=True)
class _Tool:
    definition: ToolDefinition
    arguments: type[BaseModel]
    run: Callable[[Any], Awaitable[dict[str, Any]]]


class Toolbox:
    def __init__(
        self,
        climate: ClimateTool,
        advisory: AdvisoryTool,
        tracer_provider: TracerProvider,
        meter_provider: MeterProvider,
    ) -> None:
        self.climate = climate
        self.advisory = advisory
        self._tracer = tracer_provider.get_tracer(SCOPE)
        self._duration = meter_provider.get_meter(SCOPE).create_histogram(
            "gen_ai.execute_tool.duration", "s", "Time of a tool call"
        )
        tools = [
            _define(
                "get_climate",
                "Typical daytime high, night low, and number of wet days for each month at a "
                "place, averaged over past years. Not a forecast. For a country or region the "
                "numbers are from one town, named in `at`.",
                ClimateArguments,
                self._run_climate,
            ),
            _define(
                "get_travel_advisory",
                "The US State Department's current travel advisory for the country of a place: "
                "level 1 (normal precautions) to 4 (do not travel), and the reasons.",
                AdvisoryArguments,
                self._run_advisory,
            ),
        ]
        self._tools = {tool.definition.name: tool for tool in tools}

    @property
    def definitions(self) -> list[ToolDefinition]:
        return [tool.definition for tool in self._tools.values()]

    async def run(self, call: ToolCall) -> str:
        """Run what the model asked for and return JSON for it to read.

        Arguments come from a model, so a wrong tool name or wrong arguments are an answer to it
        and not an exception.
        """
        tool = self._tools.get(call.name)
        if tool is None:
            return json.dumps({"status": "error", "message": "There is no tool with this name."})
        name = tool.definition.name
        labels = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name}
        started = time.perf_counter()
        with self._tracer.start_as_current_span(
            f"execute_tool {name}",
            kind=SpanKind.INTERNAL,
            attributes=labels | {"gen_ai.tool.type": "function", "gen_ai.tool.call.id": call.id},
        ) as span:
            try:
                arguments = tool.arguments.model_validate_json(call.arguments)
            except ValidationError as error:
                problems = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()]
                output: dict[str, Any] = {
                    "status": "error",
                    "reason": "invalid_arguments",
                    "message": "; ".join(problems[:5]),
                }
            else:
                output = await tool.run(arguments)
            if output["status"] != "ok":
                # An unknown climate is a normal answer. The reason is one of a few fixed words.
                labels = labels | {"error.type": output["reason"]}
                span.set_attribute("error.type", output["reason"])
                span.set_status(Status(StatusCode.ERROR, output["reason"]))
        self._duration.record(time.perf_counter() - started, labels)
        return json.dumps(output, ensure_ascii=False)

    async def _run_climate(self, arguments: ClimateArguments) -> dict[str, Any]:
        return describe_climate(await self.climate.get(arguments.place_id), arguments.month)

    async def _run_advisory(self, arguments: AdvisoryArguments) -> dict[str, Any]:
        return describe_advisory(await self.advisory.get(arguments.place_id))

    async def close(self) -> None:
        await self.climate.close()


def describe_climate(found: ClimateResult, month: int | None = None) -> dict[str, Any]:
    result = found.model_dump(mode="json", exclude_none=True)
    if climate := result.pop("climate", None):
        months = climate["months"]
        if month is not None:
            months = [months[month - 1]]
        result |= {
            "place": climate["place"],
            "at": climate.get("at", climate["place"]),
            "years": f"{climate['first_year']}-{climate['last_year']}",
            "months": months,
        }
    return result


def describe_advisory(found: AdvisoryResult) -> dict[str, Any]:
    result = found.model_dump(mode="json", exclude_none=True)
    if advisory := result.pop("advisory", None):
        summary = advisory["summary"]
        if len(summary) > MAX_SUMMARY:
            cut = summary.rfind("\n", 0, MAX_SUMMARY)
            advisory["summary"] = summary[: cut if cut > 0 else MAX_SUMMARY]
            advisory["summary_is_shortened"] = True
        result |= advisory
    return result


def _define(
    name: str,
    description: str,
    arguments: type[BaseModel],
    run: Callable[[Any], Awaitable[dict[str, Any]]],
) -> _Tool:
    return _Tool(ToolDefinition(name, description, strict_schema(arguments)), arguments, run)
