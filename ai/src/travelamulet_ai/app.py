"""The HTTP application."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request, Response
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from psycopg_pool import PoolTimeout
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from travelamulet_ai.answers.api import RegionCache, answers_router
from travelamulet_ai.answers.graph import Deps, Limits
from travelamulet_ai.answers.observe import AnswerObserver
from travelamulet_ai.daily_usage import connector
from travelamulet_ai.database import facts_pool, search_pool
from travelamulet_ai.llm import ModelClient, ModelSettings
from travelamulet_ai.local_models import LocalModels
from travelamulet_ai.models import folder_of
from travelamulet_ai.search.api import search_router
from travelamulet_ai.search.engine import IndexNotReadyError, Models, SearchEngine
from travelamulet_ai.search.rerank import RERANKER, CrossEncoder, Reranker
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


def load_models(settings: Settings) -> tuple[Models, Reranker]:
    """The re-ranker is loaded now, and the embedding models with the index versions."""
    reranker = CrossEncoder(
        folder_of(settings.models_dir, RERANKER), threads=settings.model_threads
    )
    return LocalModels(settings.models_dir, settings.model_threads), reranker


@asynccontextmanager
async def open_search(
    settings: Settings,
    telemetry: Telemetry,
    models: Callable[[Settings], tuple[Models, Reranker]],
) -> AsyncIterator[SearchEngine | None]:
    """Load the models and open the connections, once for the life of the process."""
    if not settings.database_url:
        logger.warning("DATABASE_URL is empty, so search is off")
        yield None
        return
    embedding_models, reranker = await asyncio.to_thread(models, settings)

    pool = search_pool(
        settings.database_url, settings.service_name, settings.search_timeout_seconds
    )
    # It does not wait for the database: readiness says when that is there.
    await pool.open()
    engine = SearchEngine(
        pool, embedding_models, reranker, telemetry.tracer_provider, telemetry.meter_provider
    )
    preparing = asyncio.create_task(engine.prepare_models_forever())
    try:
        yield engine
    finally:
        preparing.cancel()
        await asyncio.wait({preparing})
        await pool.close()


def create_app(
    settings: Settings,
    telemetry: Telemetry,
    models: Callable[[Settings], tuple[Models, Reranker]] = load_models,
) -> FastAPI:
    facts = (
        facts_pool(settings.database_url, settings.service_name) if settings.database_url else None
    )
    # Without a database every use of `connect` fails, and the tools say that they know nothing.
    connect = facts.connection if facts else connector("")
    toolbox = build_toolbox(
        ToolSettings(), connect, telemetry.tracer_provider, telemetry.meter_provider
    )
    model_settings = ModelSettings()
    model = ModelClient.from_settings(
        model_settings,
        connect if facts else None,
        telemetry.tracer_provider,
        telemetry.meter_provider,
    )
    model_name = None if model_settings.provider == "none" else model_settings.model
    observer = AnswerObserver(telemetry.tracer_provider, telemetry.meter_provider)

    def answer_deps(engine: SearchEngine, regions: RegionCache) -> Deps:
        async def index_version() -> int | None:
            try:
                return (await engine.check()).id
            except (IndexNotReadyError, PoolTimeout, psycopg.Error):
                return None

        return Deps(
            search=engine,
            tools=toolbox,
            model=model,
            model_name=model_name,
            regions=regions.get,
            index_version=index_version,
            observe=observer,
            limits=Limits(settings.answer_timeout_seconds, settings.search_timeout_seconds),
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info("server starting", extra={"version": settings.app_version})
        filling = None
        if facts:
            await facts.open()
            filling = asyncio.create_task(toolbox.climate.fill_forever())
        try:
            async with open_search(settings, telemetry, models) as search:
                app.state.search = search
                app.state.answers = None
                if search:
                    regions = RegionCache(search.regions)
                    regions.start_reading()
                    app.state.answers = answer_deps(search, regions)
                yield
        finally:
            if filling:
                filling.cancel()
                await asyncio.wait({filling})
            await model.close()
            await toolbox.close()
            if facts:
                await facts.close()
        telemetry.shutdown()

    app = FastAPI(title="TravelAmulet AI service", version=settings.app_version, lifespan=lifespan)
    app.add_middleware(RequestLogMiddleware)

    @app.get("/healthz")
    async def healthz() -> Status:
        """Report that the process answers."""
        return Status()

    @app.get("/readyz")
    async def readyz(request: Request, response: Response) -> Status:
        """Report that a search would work: the models are loaded, the database answers, and its
        active index fits the model."""
        engine: SearchEngine | None = request.app.state.search
        if engine is not None:
            try:
                async with asyncio.timeout(2):
                    await engine.check()
            except (IndexNotReadyError, PoolTimeout, psycopg.Error, TimeoutError) as error:
                logger.warning("not ready", extra={"reason": type(error).__name__})
                response.status_code = 503
                return Status(status="not ready")
        return Status()

    @app.get("/v1/hello")
    async def hello() -> ServiceInfo:
        return ServiceInfo(name=settings.service_name, version=settings.app_version)

    app.include_router(tools_router(toolbox))
    app.include_router(search_router(settings.search_timeout_seconds))
    app.include_router(answers_router(model_name))

    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=telemetry.tracer_provider,
        meter_provider=telemetry.meter_provider,
        excluded_urls="/healthz$,/readyz$",
        exclude_spans=["receive", "send"],
    )

    return app
