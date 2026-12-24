"""POST /v1/search. Only the Go API calls it, inside the cluster."""

import asyncio
import logging
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from travelamulet_ai.search.engine import (
    IndexNotReadyError,
    Query,
    SearchEngine,
    UnknownIndexError,
    Version,
)
from travelamulet_ai.search.filters import DEFAULT_KINDS, Filters, UnknownRegionError

logger = logging.getLogger(__name__)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Kind = Literal[
    "country", "region", "city", "district", "park", "itinerary", "continent", "topic", "other"
]


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region_in: list[Text] = Field(default=[], max_length=50)
    region_not_in: list[Text] = Field(default=[], max_length=50)
    kinds: list[Kind] = Field(default=list(DEFAULT_KINDS), min_length=1, max_length=9)


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    version: Version = Version.HYBRID_RERANK
    filters: SearchFilters = SearchFilters()
    limit: int = Field(default=10, ge=1, le=50)
    passages_per_place: int = Field(default=3, ge=1, le=10)
    rerank: int = Field(default=Query("").rerank, ge=1, le=100)
    # For comparing an index version that is ready with the active one. The Go API never sends it.
    index: int | None = Field(default=None, ge=1)


class Passage(BaseModel):
    id: str
    section_path: str
    text: str
    score: float


class Place(BaseModel):
    id: str
    title: str
    url: str
    kind: str
    country: str | None
    breadcrumb: str
    score: float
    passages: list[Passage]


class Index(BaseModel):
    id: int
    model: str


class SearchResponse(BaseModel):
    """Scores order one response. They mean different things in different versions."""

    version: Version
    index: Index | None
    places: list[Place]
    stage_seconds: dict[str, float]


class Problem(BaseModel):
    detail: str
    unknown_regions: list[str] | None = None


def problem(status: int, detail: str, unknown_regions: list[str] | None = None) -> JSONResponse:
    body = Problem(detail=detail, unknown_regions=unknown_regions)
    headers = {"retry-after": "2"} if status == 503 else None
    return JSONResponse(body.model_dump(exclude_none=True), status, headers)


def search_router(timeout: float) -> APIRouter:
    router = APIRouter()

    @router.post(
        "/v1/search",
        response_model=SearchResponse,
        responses={status: {"model": Problem} for status in (422, 503, 504)},
    )
    async def search(body: SearchRequest, request: Request) -> SearchResponse | JSONResponse:
        """Find places for a question, each with the passages that support it."""
        engine: SearchEngine | None = request.app.state.search
        if engine is None:
            return problem(503, "search is not configured")
        query = Query(
            text=body.query,
            version=body.version,
            filters=Filters(
                body.filters.region_in, body.filters.region_not_in, tuple(body.filters.kinds)
            ),
            places=body.limit,
            passages_per_place=body.passages_per_place,
            rerank=body.rerank,
            index=body.index,
        )
        try:
            async with asyncio.timeout(timeout):
                result = await engine.search(query)
        except UnknownRegionError as error:
            return problem(422, str(error), error.names)
        except UnknownIndexError as error:
            return problem(422, str(error))
        except (TimeoutError, psycopg.errors.QueryCanceled):
            return problem(504, "the search took too long")
        except (IndexNotReadyError, PoolTimeout, psycopg.OperationalError):
            logger.warning("search is not available", exc_info=True)
            return problem(503, "search is not available")
        return SearchResponse.model_validate(
            {
                "version": body.version,
                "index": result.index,
                "places": result.places,
                "stage_seconds": result.stage_seconds,
            },
            from_attributes=True,
        )

    return router
