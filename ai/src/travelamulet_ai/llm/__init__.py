"""The one way this service calls a language model. docs/model-interface.md explains it."""

from travelamulet_ai.llm.client import ModelClient
from travelamulet_ai.llm.prompts import Prompt, load_prompt
from travelamulet_ai.llm.settings import ModelSettings
from travelamulet_ai.llm.types import (
    Completion,
    Request,
    Structured,
    ToolCall,
    ToolDefinition,
    ToolOutput,
    Unavailable,
    User,
)

__all__ = [
    "Completion",
    "ModelClient",
    "ModelSettings",
    "Prompt",
    "Request",
    "Structured",
    "ToolCall",
    "ToolDefinition",
    "ToolOutput",
    "Unavailable",
    "User",
    "load_prompt",
]
