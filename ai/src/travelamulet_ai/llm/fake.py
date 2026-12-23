"""A provider that replays a script. For tests, here and in the modules that call a model."""

import asyncio
from collections.abc import AsyncGenerator, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from travelamulet_ai.llm.provider import ProviderCall, ProviderError, Reply
from travelamulet_ai.llm.types import Completion, ToolCall, Usage


@dataclass(frozen=True, slots=True)
class Scripted:
    """One reply. `chunks` can hold anything, broken JSON included."""

    chunks: Sequence[str] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=lambda: Usage(input_tokens=100, output_tokens=20))
    finish_reason: Literal["stop", "tool_calls", "length", "content_filter"] | None = None
    refused: bool = False
    delay: float = 0  # Seconds before every chunk.
    error: ProviderError | None = None  # Raised after the chunks, so also in the middle.


class FakeProvider:
    name: Literal["fake"] = "fake"

    def __init__(self, script: Iterable[Scripted | str], model: str = "fake-model") -> None:
        self.model = model
        self.calls: list[ProviderCall] = []
        self._script = iter(script)

    async def stream(self, call: ProviderCall) -> AsyncGenerator[str | Reply]:
        self.calls.append(call)
        step = next(self._script, None)
        if step is None:
            raise AssertionError(f"the script has no reply for call {len(self.calls)}")
        if isinstance(step, str):
            step = Scripted([step])
        for chunk in step.chunks or [""]:
            await asyncio.sleep(step.delay)
            if chunk:
                yield chunk
        if step.error:
            raise step.error
        finish_reason = step.finish_reason or ("tool_calls" if step.tool_calls else "stop")
        yield Reply(
            Completion(
                text="".join(step.chunks),
                tool_calls=step.tool_calls,
                finish_reason=finish_reason,
                usage=step.usage,
                model=self.model,
            ),
            refused=step.refused,
        )

    async def close(self) -> None:
        pass
