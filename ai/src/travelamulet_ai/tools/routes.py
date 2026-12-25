"""Climate and advisory of a place over HTTP, for the website's place pages. Only the Go API can
reach this service."""

from fastapi import APIRouter, Response, status

from travelamulet_ai.tools.advisory import AdvisoryResult
from travelamulet_ai.tools.climate import ClimateResult
from travelamulet_ai.tools.toolbox import Toolbox

# An unknown climate or a country without an advisory is an answer, with status 200. These are not.
STATUS_BY_REASON = {
    # Not an error, and not the last word either: only 200 is.
    "pending": status.HTTP_202_ACCEPTED,
    "daily_limit": status.HTTP_202_ACCEPTED,
    "unknown_place": status.HTTP_404_NOT_FOUND,
    "source_unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
    "source_limit": status.HTTP_503_SERVICE_UNAVAILABLE,
    "storage_unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
    "not_loaded": status.HTTP_503_SERVICE_UNAVAILABLE,
}


RETRY_AFTER = {"Retry-After": "2"}


def note_status(response: Response, reason: str | None) -> None:
    response.status_code = STATUS_BY_REASON.get(reason or "", 200)
    if response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
        response.headers.update(RETRY_AFTER)


def tools_router(toolbox: Toolbox) -> APIRouter:
    router = APIRouter(prefix="/v1/places/{place_id}", tags=["places"])

    @router.get("/climate")
    async def climate(place_id: str, response: Response) -> ClimateResult:
        result = await toolbox.climate.get(place_id)
        note_status(response, result.reason)
        return result

    @router.get("/advisory")
    async def advisory(place_id: str, response: Response) -> AdvisoryResult:
        result = await toolbox.advisory.get(place_id)
        note_status(response, result.reason)
        return result

    return router
