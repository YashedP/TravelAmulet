"""The `openai` and `local` providers. Both speak OpenAI's Responses API through its SDK, so
development with a local model runs the code that production runs."""

import json
import logging
from collections.abc import AsyncGenerator
from typing import Any, Literal

import httpx2
import openai

from travelamulet_ai.llm.provider import ProviderCall, ProviderError, Reply
from travelamulet_ai.llm.settings import ModelSettings
from travelamulet_ai.llm.types import Completion, ToolCall, ToolOutput, Usage, User

OPENAI_URL = "https://api.openai.com/v1"

# The SDK logs whole requests at DEBUG. ANSWER_DEBUG_LOG_CONTENT is the one way to log prompts.
logging.getLogger("openai").setLevel(logging.INFO)


class ResponsesProvider:
    def __init__(
        self, settings: ModelSettings, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self.name: Literal["local", "openai"] = (
            "openai" if settings.provider == "openai" else "local"
        )
        self.model = settings.model
        self._effort = settings.reasoning_effort
        timeout = httpx2.Timeout(settings.timeout_seconds, connect=5)
        self._client = openai.AsyncOpenAI(
            # Ollama wants a key and ignores it. The real one never goes to another address.
            api_key=settings.openai_api_key.get_secret_value()
            if self.name == "openai"
            else "local",
            base_url=OPENAI_URL if self.name == "openai" else settings.local_url,
            max_retries=0,  # ModelClient retries, inside its deadline and budget.
            timeout=timeout,
            http_client=httpx2.AsyncClient(transport=transport, timeout=timeout),
        )

    async def close(self) -> None:
        await self._client.close()

    async def stream(self, call: ProviderCall) -> AsyncGenerator[str | Reply]:
        started = False
        try:
            async with await self._client.responses.create(**self._arguments(call)) as events:
                async for event in events:
                    started = True
                    if event.type == "response.output_text.delta":
                        yield event.delta
                    elif event.type in ("response.completed", "response.incomplete"):
                        yield _read(event.response)
                        return
                    elif event.type == "response.failed":
                        error = event.response.error
                        raise _failed(error.code if error else "")
                    elif event.type == "error":
                        raise _failed(event.code or "")
        except openai.APIStatusError as error:
            raise _refused_request(error) from error
        except openai.APITimeoutError as error:
            raise ProviderError("timeout", retryable=True, may_be_billed=True) from error
        except openai.APIConnectionError as error:
            if started:
                raise _cut() from error
            raise ProviderError("provider_error", retryable=True, may_be_billed=True) from error
        except openai.APIError as error:
            # What the SDK makes of an error event inside a stream.
            raise _failed(str(error.code or "")) from error
        except (httpx2.HTTPError, ValueError) as error:
            # The connection broke, or an event was not JSON.
            raise _cut() from error
        raise _cut()

    def _arguments(self, call: ProviderCall) -> dict[str, Any]:
        instructions = call.instructions
        arguments: dict[str, Any] = {
            "model": self.model,
            "input": [item for turn in call.turns for item in _write(turn)],
            "max_output_tokens": call.max_output_tokens,
            "store": False,
            "stream": True,
        }
        if self._effort:
            arguments["reasoning"] = {"effort": self._effort}
        if call.tools:
            arguments["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                    "strict": True,
                }
                for tool in call.tools
            ]
        if call.schema:
            name, schema = call.schema
            arguments["text"] = {
                "format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}
            }
            if self.name == "local":
                # Ollama only constrains the output with the schema. The model never sees the
                # field descriptions unless they are in its instructions.
                instructions += f"\n\nReply with JSON that fits this schema:\n{json.dumps(schema)}"
        arguments["instructions"] = instructions
        return arguments


def _write(turn: User | Completion | ToolOutput) -> list[dict[str, Any]]:
    match turn:
        case User(text):
            return [{"role": "user", "content": text}]
        case ToolOutput(call_id, text):
            return [{"type": "function_call_output", "call_id": call_id, "output": text}]
    if turn.raw_items:
        return list(turn.raw_items)
    items: list[dict[str, Any]] = []
    if turn.text:
        items.append({"role": "assistant", "content": turn.text})
    items += [
        {"type": "function_call", "call_id": c.id, "name": c.name, "arguments": c.arguments}
        for c in turn.tool_calls
    ]
    return items


def _read(response: Any) -> Reply:
    calls = tuple(
        ToolCall(item.call_id, item.name, item.arguments)
        for item in response.output
        if item.type == "function_call"
    )
    parts = [p for item in response.output if item.type == "message" for p in item.content]
    finish_reason: Literal["stop", "tool_calls", "length", "content_filter"]
    finish_reason = "tool_calls" if calls else "stop"
    if response.status == "incomplete":
        details = response.incomplete_details
        filtered = details is not None and details.reason == "content_filter"
        finish_reason = "content_filter" if filtered else "length"
    return Reply(
        Completion(
            text="".join(part.text for part in parts if part.type == "output_text"),
            # A call that was cut off has half its arguments.
            tool_calls=calls if finish_reason == "tool_calls" else (),
            finish_reason=finish_reason,
            usage=_read_usage(response.usage),
            model=response.model,
            raw_items=tuple(
                item.model_dump(mode="json", exclude_none=True) for item in response.output
            ),
        ),
        refused=any(part.type == "refusal" for part in parts),
    )


def _read_usage(usage: Any) -> Usage:
    if usage is None:
        return Usage()
    # Compatible servers leave details out.
    read, written = usage.input_tokens_details, usage.output_tokens_details
    return Usage(
        input_tokens=usage.input_tokens,
        cached_input_tokens=getattr(read, "cached_tokens", None) or 0,
        cache_write_tokens=getattr(read, "cache_write_tokens", None) or 0,
        output_tokens=usage.output_tokens,
        reasoning_tokens=getattr(written, "reasoning_tokens", None) or 0,
    )


def _cut() -> ProviderError:
    return ProviderError("stream_cut", retryable=True, may_be_billed=True)


def _failed(code: str) -> ProviderError:
    """The provider reported an error inside a stream that had begun."""
    if code == "rate_limit_exceeded":
        return ProviderError("rate_limited", retryable=True, may_be_billed=True, detail=code)
    # Without a code nothing is known, so it counts as the provider's fault.
    if code in ("", "server_error"):
        return ProviderError("provider_error", retryable=True, may_be_billed=True, detail=code)
    # What is left are objections to the content, such as invalid_prompt and bio_policy.
    return ProviderError(
        "refused", retryable=False, may_be_billed=True, about_provider=False, detail=code
    )


def _refused_request(error: openai.APIStatusError) -> ProviderError:
    code = str(error.code or "")
    detail = f"{error.status_code} {code}".strip()
    if error.status_code == 429:
        # No credit left looks like a rate limit, but waiting does not help.
        return ProviderError(
            "rate_limited",
            retryable=code != "insufficient_quota",
            may_be_billed=False,
            retry_after=_seconds(error.response.headers.get("retry-after")),
            detail=detail,
        )
    if error.status_code >= 500 or error.status_code in (408, 409):
        return ProviderError("provider_error", retryable=True, may_be_billed=False, detail=detail)
    return ProviderError(
        "rejected",
        retryable=False,
        may_be_billed=False,
        # A wrong key or model fails for everyone. The rest can be this one question.
        about_provider=error.status_code in (401, 403, 404),
        detail=detail,
    )


def _seconds(header: str | None) -> float | None:
    try:
        return max(float(header or ""), 0)
    except ValueError:
        return None
