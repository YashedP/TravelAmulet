"""The HTTP application."""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from travelamulet_ai.settings import Settings
from travelamulet_ai.telemetry import Telemetry
from travelamulet_ai.tools import ToolSettings, build_toolbox
from travelamulet_ai.tools.routes import tools_router

logger = logging.getLogger(__name__)

# Probes arrive every few seconds and say nothing, so they are not logged or traced.
PROBE_PATHS = frozenset({"/healthz", "/readyz"})


class Status(BaseModel):
    status: str = "ok"


class ServiceInfo(BaseModel):
    name: str
    version: str


class RequestLogMiddleware:
    """Print one line per request, inside the request's span."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in PROBE_PATHS:
            await self._app(scope, receive, send)
            return

        started = time.perf_counter()
        status = 500

        async def send_and_note_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self._app(scope, receive, send_and_note_status)
        finally:
            logger.info(
                "http request",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                },
            )


def create_app(settings: Settings, telemetry: Telemetry) -> FastAPI:
    toolbox = build_toolbox(ToolSettings(), telemetry.tracer_provider, telemetry.meter_provider)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info("server starting", extra={"version": settings.app_version})
        yield
        await toolbox.close()
        telemetry.shutdown()

    app = FastAPI(title="TravelAmulet AI service", version=settings.app_version, lifespan=lifespan)
    app.add_middleware(RequestLogMiddleware)

    @app.get("/healthz")
    async def healthz() -> Status:
        """Report that the process answers."""
        return Status()

    @app.get("/readyz")
    async def readyz() -> Status:
        """Report that the service can take traffic. It depends on nothing yet."""
        return Status()

    @app.get("/v1/hello")
    async def hello() -> ServiceInfo:
        return ServiceInfo(name=settings.service_name, version=settings.app_version)

    app.include_router(tools_router(toolbox))

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=telemetry.tracer_provider,
        meter_provider=telemetry.meter_provider,
        excluded_urls="/healthz$,/readyz$",
        exclude_spans=["receive", "send"],
    )

    return app
