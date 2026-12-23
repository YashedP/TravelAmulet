"""The `openai` and `local` providers against recorded and faked HTTP replies."""

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx2
import pytest

from travelamulet_ai.llm import (
    Completion,
    ModelSettings,
    ToolCall,
    ToolDefinition,
    ToolOutput,
    User,
)
from travelamulet_ai.llm.provider import ProviderCall, ProviderError, Reply
from travelamulet_ai.llm.responses import ResponsesProvider

pytestmark = pytest.mark.anyio

FIXTURES = Path(__file__).parent / "fixtures"
TEXT = (FIXTURES / "responses_text.sse").read_bytes()
TOOL_CALL = (FIXTURES / "responses_tool_call.sse").read_bytes()
SCHEMA = {
    "type": "object",
    "properties": {"month": {"type": "integer", "description": "1 to 12"}},
    "required": ["month"],
    "additionalProperties": False,
}
CLIMATE = ToolDefinition("get_climate", "The climate of a place", SCHEMA)
CALL = ProviderCall("Be brief.", [User("Where?")], [], 100)


class Server:
    def __init__(
        self, answer: httpx2.Response | Exception | Callable[[], httpx2.Response], name: str
    ) -> None:
        self.requests: list[httpx2.Request] = []

        def handle(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, httpx2.Response) else answer()

        settings = ModelSettings(
            provider=name,
            model="some-model",
            openai_api_key="test-key",
            price_input=1,
            price_output=1,
            database_url="x",
            reasoning_effort="low",
        )
        self.provider = ResponsesProvider(settings, httpx2.MockTransport(handle))

    async def read(self, call: ProviderCall = CALL) -> list[str | Reply]:
        return [event async for event in self.provider.stream(call)]

    async def fail(self) -> ProviderError:
        with pytest.raises(ProviderError) as caught:
            await self.read()
        return caught.value

    @property
    def sent(self) -> dict:
        return json.loads(self.requests[-1].content)


def sse(body: bytes) -> httpx2.Response:
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def event(kind: str, **fields: object) -> bytes:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **fields})}\n\n".encode()


def last_response(**changes: object) -> dict:
    """The recorded final response, changed into what the test needs."""
    data = TEXT.decode().rsplit("data: ", 1)[1]
    return json.loads(data)["response"] | changes


@pytest.mark.parametrize("name", ["local", "openai"])
async def test_a_recorded_text_reply(name: str) -> None:
    server = Server(sse(TEXT), name)
    *text, reply = await server.read()

    assert len(text) > 1
    completion = reply.completion
    assert "".join(text) == completion.text != ""
    assert (completion.finish_reason, completion.model) == ("stop", "qwen3.5:4b")
    assert (completion.usage.input_tokens, completion.usage.output_tokens) == (30, 11)
    assert server.sent == {
        "model": "some-model",
        "instructions": "Be brief.",
        "input": [{"role": "user", "content": "Where?"}],
        "max_output_tokens": 100,
        "reasoning": {"effort": "low"},
        "store": False,
        "stream": True,
    }


async def test_the_sdk_does_not_log_prompts(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    await Server(sse(TEXT), "openai").read()

    assert "Be brief." not in caplog.text
    assert "test-key" not in caplog.text


async def test_the_real_key_goes_only_to_openai() -> None:
    openai, local = Server(sse(TEXT), "openai"), Server(sse(TEXT), "local")
    await openai.read()
    await local.read()

    assert str(openai.requests[0].url) == "https://api.openai.com/v1/responses"
    assert openai.requests[0].headers["authorization"] == "Bearer test-key"
    assert local.requests[0].url.host == "localhost"
    assert "test-key" not in str(local.requests[0].headers)


async def test_a_recorded_tool_call_and_its_way_back() -> None:
    server = Server(lambda: sse(TOOL_CALL), "openai")
    (reply,) = await server.read(ProviderCall("", [User("How warm?")], [CLIMATE], 100))

    assert reply.completion.finish_reason == "tool_calls"
    (call,) = reply.completion.tool_calls
    assert (call.name, json.loads(call.arguments)) == (
        "get_climate",
        {"place_id": "wv-19798", "month": 3},
    )
    assert server.sent["tools"] == [
        {
            "type": "function",
            "name": "get_climate",
            "description": "The climate of a place",
            "parameters": SCHEMA,
            "strict": True,
        }
    ]

    turns = [User("How warm?"), reply.completion, ToolOutput(call.id, '{"high_c": 18}')]
    await server.read(ProviderCall("", turns, [CLIMATE], 100))
    _, function_call, output = server.sent["input"]
    assert (function_call["type"], function_call["call_id"]) == ("function_call", call.id)
    assert output == {
        "type": "function_call_output",
        "call_id": call.id,
        "output": '{"high_c": 18}',
    }


async def test_reasoning_goes_back_as_it_came() -> None:
    reasoning = {
        "id": "rs_1",
        "type": "reasoning",
        "summary": [],
        "encrypted_content": "opaque",
    }
    response = last_response(output=[reasoning, *last_response()["output"]])
    server = Server(lambda: sse(event("response.completed", response=response)), "openai")
    (reply,) = await server.read()
    await server.read(ProviderCall("", [User("Where?"), reply.completion, User("Why?")], [], 100))

    assert server.sent["input"][1] == reasoning


async def test_a_reply_from_another_provider_can_be_history() -> None:
    server = Server(sse(TEXT), "openai")
    past = Completion("Checking.", (ToolCall("c1", "get_climate", "{}"),))
    await server.read(ProviderCall("", [past], [], 100))

    assert server.sent["input"] == [
        {"role": "assistant", "content": "Checking."},
        {"type": "function_call", "call_id": "c1", "name": "get_climate", "arguments": "{}"},
    ]


async def test_only_a_local_model_reads_the_schema_in_its_instructions() -> None:
    call = ProviderCall("Read it.", [User("In May")], [], 100, ("Wish", SCHEMA))
    openai, local = Server(sse(TEXT), "openai"), Server(sse(TEXT), "local")
    await openai.read(call)
    await local.read(call)

    for server in (openai, local):
        assert server.sent["text"] == {
            "format": {"type": "json_schema", "name": "Wish", "schema": SCHEMA, "strict": True}
        }
    assert openai.sent["instructions"] == "Read it."
    assert '"description": "1 to 12"' in local.sent["instructions"]


async def test_usage_refusal_and_truncation_are_read() -> None:
    usage = {
        "input_tokens": 100,
        "input_tokens_details": {"cached_tokens": 60, "cache_write_tokens": 20},
        "output_tokens": 50,
        "output_tokens_details": {"reasoning_tokens": 30},
        "total_tokens": 150,
    }
    response = last_response(
        usage=usage, status="incomplete", incomplete_details={"reason": "max_output_tokens"}
    )
    (reply,) = await Server(sse(event("response.incomplete", response=response)), "openai").read()
    read = reply.completion.usage
    assert reply.completion.finish_reason == "length"
    assert (read.cached_input_tokens, read.cache_write_tokens, read.reasoning_tokens) == (
        60,
        20,
        30,
    )

    message = last_response()["output"][0]
    message["content"] = [{"type": "refusal", "refusal": "I can't help with that."}]
    body = event("response.completed", response=last_response(output=[message]))
    (reply,) = await Server(sse(body), "openai").read()
    assert reply.refused


@pytest.mark.parametrize(
    ("status", "code", "reason", "retryable", "about_provider"),
    [
        (429, "rate_limit_exceeded", "rate_limited", True, True),
        (429, "insufficient_quota", "rate_limited", False, True),
        (500, None, "provider_error", True, True),
        (503, None, "provider_error", True, True),
        (401, "invalid_api_key", "rejected", False, True),
        (404, "model_not_found", "rejected", False, True),
        (400, "context_length_exceeded", "rejected", False, False),
    ],
)
async def test_http_errors(
    status: int, code: str | None, reason: str, retryable: bool, about_provider: bool
) -> None:
    answer = httpx2.Response(
        status, headers={"retry-after": "7"}, json={"error": {"message": "no", "code": code}}
    )
    server = Server(answer, "openai")
    error = await server.fail()

    assert (error.reason, error.retryable, error.about_provider) == (
        reason,
        retryable,
        about_provider,
    )
    assert not error.may_be_billed
    assert error.retry_after == (7 if status == 429 else None)
    assert len(server.requests) == 1  # The SDK does not retry on its own.


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (httpx2.ConnectError("refused"), "provider_error"),
        (httpx2.ReadTimeout("slow"), "timeout"),
    ],
)
async def test_an_unreachable_provider(answer: Exception, reason: str) -> None:
    error = await Server(answer, "local").fail()
    assert (error.reason, error.retryable) == (reason, True)


async def break_after(body: bytes) -> AsyncIterator[bytes]:
    yield body
    raise httpx2.ReadError("connection reset")


async def test_a_connection_that_breaks_in_the_middle() -> None:
    half = TEXT[: TEXT.index(b"event: response.output_text.done")]
    for content in (break_after(half), half, half + b'data: {"type": "resp\n\n'):
        response = httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=content
        )
        text = []

        async def read(server: Server, text: list = text) -> None:
            async for piece in server.provider.stream(CALL):
                text.append(piece)

        with pytest.raises(ProviderError) as caught:
            await read(Server(response, "openai"))
        assert "".join(text)
        assert (caught.value.reason, caught.value.may_be_billed) == ("stream_cut", True)


@pytest.mark.parametrize(
    ("code", "reason", "about_provider"),
    [
        ("server_error", "provider_error", True),
        ("rate_limit_exceeded", "rate_limited", True),
        ("invalid_prompt", "refused", False),
    ],
)
async def test_errors_inside_a_stream(code: str, reason: str, about_provider: bool) -> None:
    failed = last_response(status="failed", output=[], error={"code": code, "message": "no"})
    for body in (
        event("response.failed", response=failed),
        event("error", code=code, message="no", param=None),
    ):
        error = await Server(sse(body), "openai").fail()
        assert (error.reason, error.about_provider) == (reason, about_provider)
        assert error.may_be_billed
