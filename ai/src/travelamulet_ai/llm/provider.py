"""What a provider has to do: turn one request into a stream of text and a final reply."""

import json
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from travelamulet_ai.llm.types import Completion, ToolDefinition, Turn, UnavailableReason


@dataclass(frozen=True, slots=True)
class ProviderCall:
    instructions: str
    turns: Sequence[Turn]
    tools: Sequence[ToolDefinition]
    max_output_tokens: int
    # The name and JSON schema of structured output, or None for text.
    schema: tuple[str, dict[str, Any]] | None = None

    def size_in_bytes(self) -> int:
        """An upper bound for the tokens a provider can read from this, framing included."""
        parts = [self.instructions, json.dumps(self.schema)]
        parts += [json.dumps([t.name, t.description, t.parameters]) for t in self.tools]
        for turn in self.turns:
            if isinstance(turn, Completion):
                parts += [turn.text, json.dumps(turn.raw_items)]
                parts += [call.name + call.arguments for call in turn.tool_calls]
            else:
                parts.append(turn.text)
        return sum(len(part.encode()) + 50 for part in parts)


@dataclass(frozen=True, slots=True)
class Reply:
    """The last event of a complete stream."""

    completion: Completion
    refused: bool = False


class ProviderError(Exception):
    def __init__(
        self,
        reason: UnavailableReason,
        *,
        retryable: bool,
        may_be_billed: bool,
        about_provider: bool = True,
        retry_after: float | None = None,
        detail: str = "",
    ) -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.retryable = retryable
        self.may_be_billed = may_be_billed
        # False when this one request is to blame. It then does not count for the breaker, or a
        # few visitors with strange questions could switch the model off for everyone.
        self.about_provider = about_provider
        self.retry_after = retry_after


class Provider(Protocol):
    name: Literal["local", "openai", "fake"]
    model: str

    def stream(self, call: ProviderCall) -> AsyncGenerator[str | Reply]:
        """Yield pieces of text and then one Reply, or raise ProviderError.

        Every caller reads the stream, also those that want the whole text: one path to test, and
        a cut connection is noticed when it happens.
        """
        ...

    async def close(self) -> None: ...
