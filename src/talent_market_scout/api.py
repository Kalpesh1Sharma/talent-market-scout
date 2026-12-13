from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from talent_market_scout.domain import HiringRequest
from talent_market_scout.analysis_models import AnalysisRequest, RegenerationRequest
from talent_market_scout.graph import utc_now
from talent_market_scout.jobs.adzuna import AdzunaProvider
from talent_market_scout.jobs.base import JobsProvider
from talent_market_scout.llms import ModelRunner
from talent_market_scout.reporting import render_markdown
from talent_market_scout.service import (
    AnalysisResponse, InvalidResumeError, PendingResponse, PostingsResponse, ReportService, ResumeConflictError, ResumeRequest,
    RunNotFoundError, RunResponse, ScoutService, open_scout_service,
)
from talent_market_scout.settings import Settings
from talent_market_scout.state import MarketReport
from talent_market_scout.storage import RunBusyError


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


def _service(request: Request) -> ScoutService:
    service = getattr(request.app.state, "scout", None)
    if service is None:
        raise HTTPException(503, "Scout execution requires enabled and configured providers.")
    return service


Scout = Annotated[ScoutService, Depends(_service)]


def _reports(request: Request) -> ReportService:
    reports = getattr(request.app.state, "reports", None)
    if reports is None:
        raise HTTPException(503, "Report service is unavailable.")
    return reports


Reports = Annotated[ReportService, Depends(_reports)]


def create_app(
    settings: Settings | None = None,
    *,
    models: ModelRunner | None = None,
    provider: JobsProvider | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> FastAPI:
    if (models is None) != (provider is None):
        raise ValueError("Inject both the jobs provider and model runner.")

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        config = settings if settings is not None else Settings()
        async with AsyncExitStack() as stack:
            active_models, active_provider = models, provider
            if active_models is None and config.scout_enable_live and config.adzuna_app_id and config.adzuna_app_key:
                if config.gemini_api_key or config.groq_api_key:
                    active_models = ModelRunner.from_settings(config)
                    active_provider = await stack.enter_async_context(AdzunaProvider(config, allow_live=True))
            if active_models is not None and active_provider is not None:
                application.state.scout = await stack.enter_async_context(
                    open_scout_service(config, active_models, active_provider, clock=clock)
                )
            analysis_models = active_models
            if analysis_models is None and config.scout_enable_analysis_models and (config.gemini_api_key or config.groq_api_key):
                analysis_models = ModelRunner.from_settings(config)
            application.state.reports = ReportService(
                config, analysis_models or ModelRunner((), timeout=config.llm_timeout_seconds, retries=0), clock,
            )
            try:
                yield
            finally:
                application.state.scout = None
                application.state.reports = None

    application = FastAPI(title="Talent Market Scout", version="0.2.0", lifespan=lifespan)

    @application.exception_handler(RunNotFoundError)
    async def unknown_run(request: Request, error: RunNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=404)

    @application.exception_handler(ResumeConflictError)
    @application.exception_handler(RunBusyError)
    async def conflict(request: Request, error: ResumeConflictError | RunBusyError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @application.exception_handler(InvalidResumeError)
    async def invalid_resume(request: Request, error: InvalidResumeError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    @application.get("/health")
    async def health() -> HealthResponse:
        return HealthResponse()

    @application.post("/runs", status_code=201)
    async def start_run(request: HiringRequest, scout: Scout) -> RunResponse:
        return await scout.start(request)

    @application.get("/runs/{run_id}")
    async def get_run(run_id: UUID, scout: Scout) -> RunResponse:
        return await scout.status(run_id)

    @application.get("/runs/{run_id}/pending")
    async def get_pending(run_id: UUID, scout: Scout) -> PendingResponse:
        return await scout.pending(run_id)

    @application.post("/runs/{run_id}/resume")
    async def resume_run(run_id: UUID, request: ResumeRequest, scout: Scout) -> RunResponse:
        return await scout.resume(run_id, request)

    @application.get("/runs/{run_id}/postings")
    async def get_postings(run_id: UUID, scout: Scout) -> PostingsResponse:
        return await scout.postings(run_id)

    @application.post("/runs/{run_id}/analyze")
    async def analyze_saved(run_id: UUID, reports: Reports, options: AnalysisRequest | None = None) -> AnalysisResponse:
        return await reports.analyze_saved(run_id, options or AnalysisRequest())

    @application.get("/runs/{run_id}/analysis")
    async def get_analysis(run_id: UUID, reports: Reports) -> AnalysisResponse:
        return await reports.analysis(run_id)

    @application.post("/runs/{run_id}/report/regenerate")
    async def regenerate_report(
        run_id: UUID, reports: Reports, options: RegenerationRequest | None = None,
    ) -> AnalysisResponse:
        return await reports.regenerate(run_id, options or RegenerationRequest())

    @application.get("/runs/{run_id}/report", response_model=MarketReport, responses={200: {"content": {"text/markdown": {}}}})
    async def get_report(
        run_id: UUID, reports: Reports, format: Literal["json", "markdown"] = "json", download: bool = False,
        version: Annotated[int | None, Query(ge=1)] = None,
    ) -> MarketReport | Response:
        brief = await reports.report(run_id, version)
        if format == "json" and not download:
            return brief
        extension = "md" if format == "markdown" else "json"
        headers = {"Content-Disposition": f'attachment; filename="market-brief-{run_id}.{extension}"'} if download else {}
        if format == "markdown":
            return Response(render_markdown(brief), media_type="text/markdown", headers=headers)
        return Response(brief.model_dump_json(indent=2), media_type="application/json", headers=headers)

    return application


app = create_app()
