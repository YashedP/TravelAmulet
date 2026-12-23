"""What an answer reads from the outside, over HTTP or from a recording.

`HttpWorld` asks a running service for searches, climates, and advisories. `Recording` keeps what
one question got, so that the same answer can be made again without a network or a model.
"""

import asyncio
import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncGenerator, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from travelamulet_ai.llm.provider import Provider, ProviderCall, Reply
from travelamulet_ai.llm.types import Completion, ToolCall, Usage
from travelamulet_ai.regions import expand
from travelamulet_ai.search.engine import FoundPassage, FoundPlace, Query, Result
from travelamulet_ai.search.vectors import ActiveIndex
from travelamulet_ai.tools.advisory import AdvisoryResult
from travelamulet_ai.tools.climate import ClimateResult
from travelamulet_ai.tools.toolbox import describe_advisory, describe_climate

type Row = tuple[str, str, str, str | None]


def read_places(path: Path) -> list[Row]:
    """Rows of id, title, kind, and parent id, from a SQLite copy or a JSON file."""
    if path.suffix == ".json":
        return [tuple(row) for row in json.loads(path.read_text(encoding="utf-8"))]
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as database:
        return database.execute("SELECT id, title, kind, parent_id FROM places").fetchall()


class HttpWorld:
    """A running AI service, usually the one in the cluster through a port-forward."""

    def __init__(self, url: str) -> None:
        self._url = url.rstrip("/")

    async def search(self, query: Query) -> Result:
        body = {
            "query": query.text,
            "version": query.version.value,
            "limit": query.places,
            "passages_per_place": query.passages_per_place,
            "rerank": query.rerank,
            "filters": {
                # The running service may be older than the groups of regions in this checkout.
                "region_in": expand(query.filters.region_in),
                "region_not_in": expand(query.filters.region_not_in),
                "kinds": list(query.filters.kinds),
            },
        }
        found = await asyncio.to_thread(self._fetch, "/v1/search", body)
        return result_of(found)

    async def run(self, call: ToolCall) -> str:
        arguments = json.loads(call.arguments)
        place = urllib.parse.quote(arguments["place_id"], safe="")
        if call.name == "get_climate":
            found = await asyncio.to_thread(self._fetch, f"/v1/places/{place}/climate")
            answer = describe_climate(ClimateResult.model_validate(found), arguments["month"])
        else:
            found = await asyncio.to_thread(self._fetch, f"/v1/places/{place}/advisory")
            answer = describe_advisory(AdvisoryResult.model_validate(found))
        return json.dumps(answer, ensure_ascii=False)

    def _fetch(self, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(  # noqa: S310 - the operator's own URL
            self._url + path,
            json.dumps(body).encode() if body is not None else None,
            {"content-type": "application/json"},
        )
        for wait in (1, 5, 20, 60, None):
            try:
                with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                    return json.load(response)
            except urllib.error.HTTPError as error:
                # A climate that is unknown for now is a 503 with the reason in it.
                if path.startswith("/v1/places/") and error.code in (404, 503):
                    return json.load(error)
                if error.code not in (503, 504) or wait is None:
                    raise
            except OSError:
                # A deploy ends the port-forward. An evaluation of an hour has to survive that.
                if wait is None:
                    raise
            time.sleep(wait)
        raise AssertionError("the last try returns or raises")


def result_of(found: dict) -> Result:
    index = found["index"]
    return Result(
        places=[
            FoundPlace(**(place | {"passages": [FoundPassage(**p) for p in place["passages"]]}))
            for place in found["places"]
        ],
        index=ActiveIndex(**({"dimensions": 0} | index)) if index else None,
        stage_seconds=found.get("stage_seconds", {}),
    )


@dataclass
class Recording:
    """Everything one answer read: searches, tool answers, and the model's replies, in order."""

    id: str
    question: str
    prompt_version: str
    model: str
    searches: dict[str, dict] = field(default_factory=dict)
    tools: dict[str, str] = field(default_factory=dict)
    replies: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Recording":
        return cls(**json.loads(path.read_text(encoding="utf-8")))

    def save(self, path: Path) -> None:
        text = json.dumps(asdict(self), ensure_ascii=False, indent=1)
        path.write_text(text + "\n", encoding="utf-8")


def search_key(query: Query) -> str:
    limits = query.filters
    return json.dumps(
        [query.text, query.version.value, list(limits.region_in), list(limits.region_not_in)],
        ensure_ascii=False,
    )


class RecordingWorld:
    """Passes questions on, and writes down the answers."""

    def __init__(self, world: HttpWorld, recording: Recording) -> None:
        self._world = world
        self._recording = recording

    async def search(self, query: Query) -> Result:
        result = await self._world.search(query)
        kept = asdict(result) | {"stage_seconds": {}}
        self._recording.searches[search_key(query)] = kept
        return result

    async def run(self, call: ToolCall) -> str:
        answer = await self._world.run(call)
        self._recording.tools[f"{call.name} {call.arguments}"] = answer
        return answer


class StaleRecordingError(Exception):
    """The code now asks for something that was not recorded."""


class ReplayWorld:
    def __init__(self, recording: Recording) -> None:
        self._recording = recording

    async def search(self, query: Query) -> Result:
        found = self._recording.searches.get(search_key(query))
        if found is None:
            raise StaleRecordingError(f"{self._recording.id}: a search that was not recorded")
        return result_of(found)

    async def run(self, call: ToolCall) -> str:
        found = self._recording.tools.get(f"{call.name} {call.arguments}")
        if found is None:
            raise StaleRecordingError(f"{self._recording.id}: a tool call that was not recorded")
        return found


class RecordingProvider:
    """A provider that also writes down its replies."""

    def __init__(self, provider: Provider, recording: Recording) -> None:
        self.name: Literal["local", "openai", "fake"] = provider.name
        self.model = provider.model
        self._provider = provider
        self._recording = recording

    async def stream(self, call: ProviderCall) -> AsyncGenerator[str | Reply]:
        async for event in self._provider.stream(call):
            if isinstance(event, Reply):
                self._recording.replies.append(
                    {
                        "text": event.completion.text,
                        "finish_reason": event.completion.finish_reason,
                        "usage": asdict(event.completion.usage),
                    }
                )
            yield event

    async def close(self) -> None:
        """The provider is shared by all questions."""


class ReplayProvider:
    """The `fake` provider with recorded replies instead of a script."""

    name: Literal["fake"] = "fake"

    def __init__(self, recording: Recording) -> None:
        self.model = recording.model
        self._replies: Iterable[dict] = iter(recording.replies)
        self._id = recording.id

    async def stream(self, call: ProviderCall) -> AsyncGenerator[str | Reply]:  # noqa: ARG002
        reply = next(iter(self._replies), None)
        if reply is None:
            raise StaleRecordingError(f"{self._id}: more model calls than were recorded")
        yield reply["text"]
        yield Reply(
            Completion(
                text=reply["text"],
                finish_reason=reply["finish_reason"],
                usage=Usage(**reply["usage"]),
                model=self.model,
            )
        )

    async def close(self) -> None:
        pass
