"""What goes into a model call and what comes out, whichever provider answers."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from travelamulet_ai.llm.prompts import Prompt

type UnavailableReason = Literal[
    "no_model",  # The provider is `none`.
    "breaker_open",  # The model failed repeatedly and is being left alone.
    "budget_exhausted",  # Today's answers or money are used up; `resets_at` is set.
    "budget_unknown",  # The database that counts them did not answer.
    "timeout",
    "rate_limited",
    "provider_error",  # The provider failed or could not be reached.
    "stream_cut",  # The connection ended in the middle of a reply.
    "rejected",  # The provider refused the request itself: a wrong key, model, or parameter.
    "refused",  # The model declined to answer.
    "truncated",  # Structured output that hit the token limit.
    "invalid_output",  # Structured output that did not fit, twice.
]


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    parameters: dict[str, Any]  # A strict JSON schema; see strict_schema().


@dataclass(frozen=True, slots=True)
class ToolCall:
    """What the model wants done. The caller decides whether and how to do it."""

    id: str
    name: str
    arguments: str  # JSON as the model wrote it: not validated.


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0  # Part of input_tokens.
    cache_write_tokens: int = 0  # Part of input_tokens too.
    output_tokens: int = 0
    reasoning_tokens: int = 0  # Part of output_tokens.


@dataclass(frozen=True, slots=True)
class User:
    text: str


@dataclass(frozen=True, slots=True)
class ToolOutput:
    call_id: str
    text: str


@dataclass(frozen=True, slots=True)
class Completion:
    """A finished reply. It is also the assistant's turn in the next request."""

    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: Literal["stop", "tool_calls", "length", "content_filter"] = "stop"
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    model: str = ""
    # The reply as the provider sent it. Reasoning models want it back unchanged.
    raw_items: tuple[dict[str, Any], ...] = field(default=(), repr=False)


type Turn = User | Completion | ToolOutput


@dataclass(frozen=True, slots=True)
class Request:
    prompt: Prompt
    turns: Sequence[Turn]
    tools: Sequence[ToolDefinition] = ()
    max_output_tokens: int | None = None
    # One answer can take several calls. Only the first one counts against the daily number of
    # answers, so that an answer that was started is not stopped by it. Money always counts.
    starts_answer: bool = True


@dataclass(frozen=True, slots=True)
class Structured[T: BaseModel]:
    value: T
    completion: Completion
    repaired: bool = False


@dataclass(frozen=True, slots=True)
class Unavailable:
    """There is no model answer. Show the search results instead."""

    reason: UnavailableReason
    resets_at: datetime | None = None


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema in the subset that strict output accepts.

    Every object is closed and requires all of its properties, so an optional field has to be
    `X | None` and arrives as null.
    """

    def tighten(node: Any) -> Any:
        if isinstance(node, list):
            return [tighten(item) for item in node]
        if not isinstance(node, dict):
            return node
        tight = {key: tighten(value) for key, value in node.items() if key != "default"}
        if isinstance(tight.get("properties"), dict):
            # A property may itself be called "default", so go back to the originals.
            tight["properties"] = {k: tighten(v) for k, v in node["properties"].items()}
            tight["required"] = list(tight["properties"])
            tight["additionalProperties"] = False
        return tight

    return tighten(model.model_json_schema())
