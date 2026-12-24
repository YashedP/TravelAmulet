"""Try the configured model for real: python -m travelamulet_ai.llm.check [text|structured|tools]

Runs a streamed answer, a structured output, and a round trip with the climate tool, and prints
the replies, times, tokens, and cost. With the provider `openai` this spends money, so it asks for
--spend-money first. docs/launch-checklist.md says what to look for.
"""

import argparse
import asyncio
import sys
import time
from datetime import UTC, datetime

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, Field

from travelamulet_ai.daily_usage import DailyUsage, connector
from travelamulet_ai.llm import (
    Completion,
    ModelClient,
    ModelSettings,
    Request,
    Structured,
    ToolOutput,
    Unavailable,
    User,
    load_prompt,
)

QUESTION = (
    "Somewhere warm in February with good climbing, under $1,500 for a week, safe to go alone"
)


class TripWish(BaseModel):
    """What a question asks for."""

    month: int | None = Field(description="1 for January to 12 for December. Null when not named.")
    budget_usd: int | None = Field(description="The most the trip may cost. Null when not named.")
    travels_alone: bool
    wishes: list[str] = Field(description="Everything else, a few words each.")


async def check_text(client: ModelClient) -> bool:
    started = time.perf_counter()
    first = None
    result: Completion | Unavailable | None = None
    facts = "Kalymnos, October: 24°C days, 18°C nights, 5 wet days. Limestone walls above the sea."
    question = f"Facts: {facts}\n\nWrite two sentences for a climber."
    async for event in client.stream(Request(load_prompt("model_check", 1), [User(question)])):
        if isinstance(event, str):
            first = first or time.perf_counter() - started
            say(event, end="")
        else:
            result = event
    say(f"\nfirst text after {first or 0:.2f} s")
    return report(result, started)


async def check_structured(client: ModelClient) -> bool:
    started = time.perf_counter()
    request = Request(load_prompt("model_check", 1), [User(QUESTION)])
    result = await client.structured(request, TripWish)
    if isinstance(result, Unavailable):
        return report(result, started)
    say(f"{result.value!r}\nrepaired: {result.repaired}")
    right = (2, 1500, True)
    wish = result.value
    return report(result, started) and right == (wish.month, wish.budget_usd, wish.travels_alone)


async def check_tools(client: ModelClient, place_id: str) -> bool:
    from travelamulet_ai.tools import ToolSettings, build_toolbox

    settings = ToolSettings()
    connect = connector(settings.database_url.get_secret_value())
    toolbox = build_toolbox(settings, connect, TracerProvider(), MeterProvider())
    prompt = load_prompt("model_check", 1)
    turns = [User(f"How warm is it in October at the place with the id {place_id}?")]
    for step in range(3):
        started = time.perf_counter()
        request = Request(prompt, turns, toolbox.definitions, starts_answer=step == 0)
        result = await client.generate(request)
        if isinstance(result, Unavailable) or not result.tool_calls:
            say(result.text if isinstance(result, Completion) else "")
            return report(result, started) and step > 0
        report(result, started)
        turns = [*turns, result]
        for call in result.tool_calls:
            output = await toolbox.run(call)
            say(f"  {call.name}({call.arguments}) -> {output[:300]}")
            turns.append(ToolOutput(call.id, output))
    say("the model never stopped calling tools")
    return False


def report(result: Completion | Structured | Unavailable | None, started: float) -> bool:
    seconds = time.perf_counter() - started
    if isinstance(result, Structured):
        result = result.completion
    if not isinstance(result, Completion):
        say(f"FAILED after {seconds:.2f} s: {result}")
        return False
    usage = result.usage
    say(
        f"{result.model}: {result.finish_reason}, {seconds:.2f} s, {usage.input_tokens} tokens in "
        f"({usage.cached_input_tokens} cached), {usage.output_tokens} out "
        f"({usage.reasoning_tokens} reasoning), ${result.cost_usd:.6f}"
    )
    return True


async def run(options: argparse.Namespace, settings: ModelSettings) -> int:
    url = settings.database_url.get_secret_value()
    connect = connector(url) if url else None
    client = ModelClient.from_settings(settings, connect, TracerProvider(), MeterProvider())
    checks = {
        "text": lambda: check_text(client),
        "structured": lambda: check_structured(client),
        "tools": lambda: check_tools(client, options.place),
    }
    failed = []
    try:
        for name in options.checks or checks:
            say(f"\n== {name}")
            if not await checks[name]():
                failed.append(name)
    finally:
        await client.close()
    if connect:
        used = await DailyUsage(connect).used(datetime.now(UTC).date())
        say(f"\ncounted today: {used}")
    say(f"\nfailed: {', '.join(failed)}" if failed else "\nall passed")
    return 1 if failed else 0


def say(text: str, end: str = "\n") -> None:
    sys.stdout.write(text + end)
    sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m travelamulet_ai.llm.check",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("checks", nargs="*", choices=["text", "structured", "tools", []])
    parser.add_argument("--place", default="wv-17855", help="a place id for the tools check")
    parser.add_argument("--spend-money", action="store_true")
    options = parser.parse_args()
    settings = ModelSettings()
    if settings.provider == "none":
        parser.error("ANSWER_MODEL_PROVIDER is none")
    if settings.provider == "openai" and not options.spend_money:
        parser.error("the provider openai costs money: add --spend-money")
    return asyncio.run(run(options, settings))


if __name__ == "__main__":
    sys.exit(main())
