from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from talent_market_scout.domain import HiringRequest
from talent_market_scout.analysis_models import AnalysisRequest, RegenerationRequest
from talent_market_scout.demo import DemoCatalog, DemoReportSummary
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


def _allow_writes(request: Request) -> None:
    if getattr(request.app.state, "read_only", False):
        raise HTTPException(403, "This Scout installation is read-only.")


write_dependencies = [Depends(_allow_writes)]
_PUBLIC_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
_PUBLIC_ROUTES = {"/health", "/demo/reports", "/runs/{run_id}/report"}
_PUBLIC_API_CONTRACT = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Scout public API contract</title>
<style>
body { max-width: 42rem; margin: 3rem auto; padding: 0 1.25rem; color: #16243a;
background: #fbfaf7; font: 1rem/1.65 system-ui, sans-serif; }
h1 { font: 2.6rem/1.1 Georgia, serif; } dd { margin: 0 0 1rem; } a { color: #274366; }
</style>
<main>
<p><a href="/reports">Browse demonstration reports</a></p>
<h1>Scout public API contract</h1>
<p>The read-only demonstration serves approved, prebuilt reports. Use the catalogue to discover IDs and versions.</p>
<dl>
<dt><code>GET /health</code></dt><dd>Check service health and the <code>X-Scout-Mode</code> header.</dd>
<dt><code>GET /demo/reports</code></dt><dd>List available report IDs, versions and evidence labels.</dd>
<dt><code>GET /runs/{run_id}/report</code></dt><dd>Retrieve the latest report or specify <code>version</code>.
Use <code>format=markdown</code> for Markdown and <code>download=true</code> for a file attachment. JSON is the default.</dd>
</dl>
<p><a href="./openapi.json">Read the public OpenAPI specification (JSON)</a></p>
</main></html>"""


def create_app(
    settings: Settings | None = None,
    *,
    models: ModelRunner | None = None,
    provider: JobsProvider | None = None,
    clock: Callable[[], datetime] = utc_now,
    frontend_dist: Path = Path("frontend/dist"),
) -> FastAPI:
    if (models is None) != (provider is None):
        raise ValueError("Inject both the jobs provider and model runner.")

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        config = settings if settings is not None else Settings()
        application.state.read_only = config.scout_read_only or config.scout_public_demo
        if config.scout_public_demo:
            application.state.demo = DemoCatalog.load(config.scout_demo_report_dir)
            application.state.public_openapi = get_openapi(
                title="Talent Market Scout public API", version=application.version,
                routes=[
                    route for route in application.routes
                    if isinstance(route, APIRoute) and route.path in _PUBLIC_ROUTES and route.methods == {"GET"}
                ],
            )
            try:
                yield
            finally:
                application.state.demo = None
            return

        async with AsyncExitStack() as stack:
            active_models, active_provider = (None, None) if config.scout_read_only else (models, provider)
            allow_live = config.scout_enable_live and not config.scout_read_only
            if active_models is None and allow_live and config.adzuna_app_id and config.adzuna_app_key:
                if config.gemini_api_key or config.groq_api_key:
                    active_models = ModelRunner.from_settings(config)
                    active_provider = await stack.enter_async_context(AdzunaProvider(config, allow_live=True))
            if active_models is not None and active_provider is not None:
                application.state.scout = await stack.enter_async_context(
                    open_scout_service(config, active_models, active_provider, clock=clock)
                )
            analysis_models = active_models
            if (
                analysis_models is None and not config.scout_read_only and config.scout_enable_analysis_models
                and (config.gemini_api_key or config.groq_api_key)
            ):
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

    @application.middleware("http")
    async def deployment_boundary(request: Request, call_next) -> Response:
        public_demo = getattr(request.app.state, "demo", None) is not None
        if getattr(request.app.state, "read_only", False) and request.method not in ("GET", "HEAD", "OPTIONS"):
            # Reject before FastAPI reads or validates a mutation body.
            response = JSONResponse({"detail": "This Scout installation is read-only."}, status_code=403)
        elif public_demo and request.method in ("GET", "HEAD") and request.url.path == "/openapi.json":
            response = JSONResponse(request.app.state.public_openapi)
        elif public_demo and request.url.path in ("/docs", "/docs/oauth2-redirect", "/redoc"):
            response = JSONResponse({"detail": "Not Found"}, status_code=404)
        else:
            response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if public_demo:
            response.headers["Content-Security-Policy"] = _PUBLIC_CSP
            response.headers["X-Frame-Options"] = "DENY"
            if request.url.path == "/demo/reports" or request.url.path.startswith("/runs/"):
                response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # Keep field-level client diagnostics without reflecting submitted values.
        return JSONResponse({"detail": [
            {key: item[key] for key in ("loc", "type", "msg")} for item in error.errors()
        ]}, status_code=422)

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

    @application.get("/health", responses={200: {"headers": {
        "X-Scout-Mode": {
            "description": "Capabilities of this Scout installation.",
            "schema": {"type": "string", "enum": ["public-demo", "read-only", "research", "saved-reports"]},
        },
    }}})
    async def health(request: Request, response: Response) -> HealthResponse:
        if getattr(request.app.state, "demo", None) is not None:
            response.headers["X-Scout-Mode"] = "public-demo"
        elif getattr(request.app.state, "read_only", False):
            response.headers["X-Scout-Mode"] = "read-only"
        elif getattr(request.app.state, "scout", None) is not None:
            response.headers["X-Scout-Mode"] = "research"
        else:
            response.headers["X-Scout-Mode"] = "saved-reports"
        return HealthResponse()

    @application.get("/demo/reports")
    async def demo_reports(request: Request) -> list[DemoReportSummary]:
        catalog: DemoCatalog | None = getattr(request.app.state, "demo", None)
        if catalog is None:
            raise HTTPException(404, "Demonstration reports are not enabled.")
        return catalog.list_reports()

    @application.get("/api-contract", include_in_schema=False)
    async def public_contract(request: Request) -> HTMLResponse:
        if getattr(request.app.state, "demo", None) is None:
            raise HTTPException(404, "Public API documentation is not enabled.")
        return HTMLResponse(_PUBLIC_API_CONTRACT)

    @application.post("/runs", status_code=201, dependencies=write_dependencies)
    async def start_run(request: HiringRequest, scout: Scout) -> RunResponse:
        return await scout.start(request)

    @application.get("/runs/{run_id}")
    async def get_run(run_id: UUID, scout: Scout) -> RunResponse:
        return await scout.status(run_id)

    @application.get("/runs/{run_id}/pending")
    async def get_pending(run_id: UUID, scout: Scout) -> PendingResponse:
        return await scout.pending(run_id)

    @application.post("/runs/{run_id}/resume", dependencies=write_dependencies)
    async def resume_run(run_id: UUID, request: ResumeRequest, scout: Scout) -> RunResponse:
        return await scout.resume(run_id, request)

    @application.get("/runs/{run_id}/postings")
    async def get_postings(run_id: UUID, scout: Scout) -> PostingsResponse:
        return await scout.postings(run_id)

    @application.post("/runs/{run_id}/analyze", dependencies=write_dependencies)
    async def analyze_saved(run_id: UUID, reports: Reports, options: AnalysisRequest | None = None) -> AnalysisResponse:
        return await reports.analyze_saved(run_id, options or AnalysisRequest())

    @application.get("/runs/{run_id}/analysis")
    async def get_analysis(run_id: UUID, reports: Reports) -> AnalysisResponse:
        return await reports.analysis(run_id)

    @application.post("/runs/{run_id}/report/regenerate", dependencies=write_dependencies)
    async def regenerate_report(
        run_id: UUID, reports: Reports, options: RegenerationRequest | None = None,
    ) -> AnalysisResponse:
        return await reports.regenerate(run_id, options or RegenerationRequest())

    @application.get("/runs/{run_id}/report", response_model=MarketReport, responses={200: {"content": {"text/markdown": {}}}})
    async def get_report(
        run_id: UUID, request: Request, format: Literal["json", "markdown"] = "json", download: bool = False,
        version: Annotated[int | None, Query(ge=1)] = None,
    ) -> MarketReport | Response:
        catalog: DemoCatalog | None = getattr(request.app.state, "demo", None)
        if catalog is None:
            brief = await _reports(request).report(run_id, version)
        else:
            brief = catalog.get(run_id, version)
            if brief is None:
                raise RunNotFoundError("Demonstration report or version not found.")
        if format == "json" and not download:
            return brief
        extension = "md" if format == "markdown" else "json"
        headers = {"Content-Disposition": f'attachment; filename="market-brief-{run_id}.{extension}"'} if download else {}
        if format == "markdown":
            return Response(render_markdown(brief), media_type="text/markdown", headers=headers)
        return Response(brief.model_dump_json(indent=2), media_type="application/json", headers=headers)

    dist = frontend_dist.resolve()
    if (dist / "index.html").is_file() and (dist / "assets").is_dir():
        application.mount("/assets", StaticFiles(directory=dist / "assets"), name="frontend-assets")

        @application.get("/scout.svg", include_in_schema=False)
        async def frontend_icon() -> FileResponse:
            return FileResponse(dist / "scout.svg", media_type="image/svg+xml")

        @application.get("/", include_in_schema=False)
        @application.get("/history", include_in_schema=False)
        @application.get("/reports", include_in_schema=False)
        @application.get("/research/{run_id}", include_in_schema=False)
        @application.get("/research/{run_id}/report", include_in_schema=False)
        async def frontend() -> FileResponse:
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return application


app = create_app()
