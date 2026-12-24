"""POST /v2/answers and GET /v2/answers/version. docs/internal-api.md is the contract."""

import asyncio
import logging
import os
import random
import time
import unicodedata
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from typing import Annotated

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg_pool import PoolTimeout
from pydantic import AfterValidator, BaseModel, Field

from travelamulet_ai.answers.events import KEEP_ALIVE, Event, error
from travelamulet_ai.answers.graph import PROMPT_VERSION, Deps, answer
from travelamulet_ai.regions import Regions
from travelamulet_ai.search.engine import IndexNotReadyError, SearchEngine

logger = logging.getLogger(__name__)

KEEP_ALIVE_SECONDS = 5.0  # The contract asks for one every 10.
REGIONS_SECONDS = 3600
MAX_QUESTION = 400
RETRY_AFTER = "2"  # Seconds, when no database connection was free.


def _one_line(question: str) -> str:
    if question != question.strip() or not question:
        raise ValueError("must be trimmed and not empty")
    if any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in question):
        raise ValueError("must be one line without control characters")
    return question


class AnswerRequest(BaseModel):
    """Fields that this version does not know are ignored: the contract allows new ones."""

    question: Annotated[str, Field(max_length=MAX_QUESTION), AfterValidator(_one_line)]
    write: bool = True


class AnswerVersions(BaseModel):
    prompt_version: str | None
    model: str | None
    index_version: int | None = None


class RegionCache:
    """The names of all places, read again every hour. An old list is better than none."""

    def __init__(self, read: Callable[[], Awaitable[Regions]]) -> None:
        self._read = read
        self._regions: Regions | None = None
        self._read_at = 0.0
        self._turn = asyncio.Lock()

    async def get(self) -> Regions:
        if self._regions and time.monotonic() - self._read_at < REGIONS_SECONDS:
            return self._regions
        async with self._turn:
            if self._regions is None or time.monotonic() - self._read_at >= REGIONS_SECONDS:
                try:
                    self._regions = await self._read()
                except (psycopg.Error, PoolTimeout):
                    if self._regions is None:
                        raise
                    logger.warning("the list of places could not be read again")
                self._read_at = time.monotonic()
        return self._regions


# asyncio keeps only weak references, and an answer that is being stopped has no other owner.
_running: set[asyncio.Task[None]] = set()


async def encode(
    events: AsyncGenerator[Event], keep_alive: float = KEEP_ALIVE_SECONDS
) -> AsyncIterator[str]:
    """The stream as text, with a comment whenever nothing else is sent for a while.

    The answer runs in a task of its own. Whatever ends this generator, a visitor who leaves
    included, cancels the task, and with it the search or the model call it waits for.
    """
    queue: asyncio.Queue[Event | None] = asyncio.Queue()

    async def produce() -> None:
        ended = False
        try:
            async with aclosing(events):
                async for event in events:
                    ended = event.name in ("done", "error")
                    queue.put_nowait(event)
        except Exception:
            # Anything a step expects became an ending already. This is a bug.
            logger.exception("an answer failed")
        if not ended:
            queue.put_nowait(error("internal"))
        queue.put_nowait(None)

    task = asyncio.create_task(produce())
    _running.add(task)
    task.add_done_callback(_running.discard)
    try:
        while True:
            try:
                async with asyncio.timeout(keep_alive):
                    event = await queue.get()
            except TimeoutError:
                yield KEEP_ALIVE
                continue
            if event is None:
                return
            yield event.encode()
    finally:
        task.cancel()
        # Not `await task`: when a visitor leaves, this wait is itself cancelled, again and again,
        # and awaiting the task would pass each of these on and cut its cleaning up short.
        await asyncio.wait({task})


def answers_router(model_name: str | None) -> APIRouter:
    router = APIRouter()

    @router.post("/v2/answers", response_model=None)
    async def answers(body: AnswerRequest, request: Request) -> StreamingResponse | JSONResponse:
        """Answer a question as a stream of events."""
        engine: SearchEngine | None = request.app.state.search
        deps: Deps | None = request.app.state.answers
        # DRILL: this commit is bad on purpose and is reverted right after. docs/releases.md.
        if os.environ.get("KUBERNETES_SERVICE_HOST") and random.random() < 0.3:  # noqa: S311
            raise RuntimeError("drill: a release that must be taken back")
        if engine is None or deps is None:
            return JSONResponse({"detail": "search is not configured"}, 503)
        try:
            # After the first byte there is no status left to say that search is down.
            async with asyncio.timeout(3):
                await engine.check()
        except (IndexNotReadyError, PoolTimeout, psycopg.Error):
            return JSONResponse(
                {"detail": "search is not available"}, 503, {"retry-after": RETRY_AFTER}
            )
        except TimeoutError:
            return JSONResponse({"detail": "the database took too long"}, 504)
        return StreamingResponse(
            encode(answer(deps, body.question, write=body.write)),
            media_type="text/event-stream",
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    @router.get("/v2/answers/version")
    async def version() -> AnswerVersions:
        """What would write the next answer. The Go API reads the active index itself."""
        return AnswerVersions(
            prompt_version=PROMPT_VERSION if model_name else None, model=model_name
        )

    return router
