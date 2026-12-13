import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from copy import copy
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
from talent_market_scout.sandbox import Sandbox, SandboxBodyLimit, SandboxHiringRequest, SessionRequest, SessionView, cookie_policy, sandbox_write
from talent_market_scout.service import (
    AnalysisResponse, InvalidResumeError, PendingResponse, PostingsResponse, ReportService, ResumeConflictError, ResumeRequest,
    RunNotFoundError, RunResponse, ScoutService, open_scout_service,
)
from talent_market_scout.settings import PublicSettings, Settings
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


def _sandbox(request: Request) -> Sandbox:
    sandbox = getattr(request.app.state, "sandbox", None)
    if sandbox is None:
        raise HTTPException(404, "The interactive sandbox is unavailable.")
    return sandbox


def _sandbox_token(request: Request) -> str | None:
    return request.cookies.get(cookie_policy(request)[0])


PublicSandbox = Annotated[Sandbox, Depends(_sandbox)]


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
_SANDBOX_API = {
    "/sandbox/session", "/sandbox/runs", "/sandbox/runs/{run_id}", "/sandbox/runs/{run_id}/pending",
    "/sandbox/runs/{run_id}/resume", "/sandbox/runs/{run_id}/report",
}
_SANDBOX_OWNERSHIP = {404: {"description": "This run or report is unavailable to the session."},
                      410: {"description": "The session expired, was replaced or the service restarted."}}
_SANDBOX_WRITES = {
    403: {"description": "Cross-origin browser submission rejected."},
    408: {"description": "The request body did not arrive in time."},
    409: {"description": "The run or checkpoint changed, or the session is already processing a response."},
    413: {"description": "The JSON body exceeds 4 KiB."},
    415: {"description": "Send the request as application/json."},
    429: {"description": "The sandbox session or execution limit was reached."},
    503: {"description": "Execution ended before a safe checkpoint could be returned."},
}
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
_SANDBOX_CONTRACT = """
<h2>Interactive sandbox</h2>
<p><a href="/sandbox">Open the interactive sandbox</a> to run the graph on fictional evidence.</p>
<dl>
<dt><code>POST /sandbox/session</code></dt><dd>Send an empty JSON object to open or recover a temporary session.
Send <code>{"reset":true}</code> to replace your session. Keep the session cookie on subsequent requests.</dd>
<dt><code>POST /sandbox/runs</code></dt><dd>Send a role and location for Data Analyst in Bangalore, India,
or Engineer in Texas, USA. The same request in the same session returns its existing run.</dd>
<dt><code>GET /sandbox/runs/{run_id}</code> and <code>GET /sandbox/runs/{run_id}/pending</code></dt>
<dd>Read your run and its pending LangGraph interaction.</dd>
<dt><code>POST /sandbox/runs/{run_id}/resume</code></dt><dd>Send the current interaction ID and reply.
Choose Mechanical Engineer for Texas, then approve or cancel the fixed plan.</dd>
<dt><code>GET /sandbox/runs/{run_id}/report</code></dt><dd>Read or download your generated report as JSON or Markdown.</dd>
</dl>
<p>One run per browser session. Sessions and downloads expire after 15 minutes or a server restart.
Writes accept up to 4 KiB of same-origin JSON. Capacity is 24 sessions and two simultaneous graph executions.
Private research writes stay blocked.</p>"""


def _report_response(brief: MarketReport, format: Literal["json", "markdown"], download: bool) -> MarketReport | Response:
    if format == "json" and not download:
        return brief
    extension = "md" if format == "markdown" else "json"
    headers = {"Content-Disposition": f'attachment; filename="market-brief-{brief.run_id}.{extension}"'} if download else {}
    if format == "markdown":
        return Response(render_markdown(brief), media_type="text/markdown", headers=headers)
    return Response(brief.model_dump_json(indent=2), media_type="application/json", headers=headers)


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
        # Explicit public deployments read only public configuration from process variables.
        public = settings if settings is not None else PublicSettings.from_process()
        if settings is None and not public.scout_public_demo and not public.scout_public_sandbox:
            public = Settings()
            if public.scout_public_sandbox:
                raise ValueError("Set public sandbox flags in the process environment to bypass private dotenv settings.")
        if public.scout_public_sandbox and not public.scout_public_demo:
            raise ValueError("SCOUT_PUBLIC_SANDBOX requires SCOUT_PUBLIC_DEMO.")
        if public.scout_public_demo:
            application.state.read_only = True
            application.state.demo = DemoCatalog.load(public.scout_demo_report_dir)
            sandbox = Sandbox(clock) if public.scout_public_sandbox else None
            application.state.sandbox = sandbox
            routes = []
            for route in application.routes:
                if not isinstance(route, APIRoute):
                    continue
                if route.path in _PUBLIC_ROUTES and route.methods == {"GET"}:
                    routes.append(route)
                elif sandbox is not None and route.path in _SANDBOX_API:
                    public_route = copy(route)
                    public_route.include_in_schema = True
                    routes.append(public_route)
            application.state.public_openapi = get_openapi(
                title="Talent Market Scout public API", version=application.version, routes=routes,
            )
            if sandbox is not None:
                schema = application.state.public_openapi
                schema["components"]["securitySchemes"] = {"SandboxSession": {
                    "type": "apiKey", "in": "cookie", "name": "__Host-scout-sandbox",
                    "description": "Issued by POST /sandbox/session. Loopback HTTP uses scout-sandbox instead.",
                }}
                for path in _SANDBOX_API - {"/sandbox/session"}:
                    for operation in schema["paths"][path].values():
                        operation["security"] = [{"SandboxSession": []}]
            reaper = asyncio.create_task(sandbox.reap()) if sandbox else None
            try:
                yield
            finally:
                if reaper:
                    reaper.cancel()
                    with suppress(asyncio.CancelledError):
                        await reaper
                application.state.sandbox = None
                application.state.demo = None
            return

        assert isinstance(public, Settings)
        config = public
        application.state.read_only = config.scout_read_only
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
    application.add_middleware(SandboxBodyLimit)

    @application.middleware("http")
    async def deployment_boundary(request: Request, call_next) -> Response:
        public_demo = getattr(request.app.state, "demo", None) is not None
        interactive = getattr(request.app.state, "sandbox", None) is not None
        sandbox_mutation = interactive and sandbox_write(request.method, request.url.path)
        if getattr(request.app.state, "read_only", False) and request.method not in ("GET", "HEAD", "OPTIONS") and not sandbox_mutation:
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
            if request.url.path == "/demo/reports" or request.url.path.startswith(("/runs/", "/sandbox/")):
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
            "schema": {"type": "string", "enum": ["public-sandbox", "public-demo", "read-only", "research", "saved-reports"]},
        },
    }}})
    async def health(request: Request, response: Response) -> HealthResponse:
        if getattr(request.app.state, "sandbox", None) is not None:
            response.headers["X-Scout-Mode"] = "public-sandbox"
        elif getattr(request.app.state, "demo", None) is not None:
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
        contract = _PUBLIC_API_CONTRACT
        if getattr(request.app.state, "sandbox", None) is not None:
            contract = contract.replace("</main>", f"{_SANDBOX_CONTRACT}</main>")
        return HTMLResponse(contract)

    @application.post("/sandbox/session", include_in_schema=False, responses=_SANDBOX_WRITES)
    async def sandbox_session(body: SessionRequest, request: Request, response: Response, sandbox: PublicSandbox) -> SessionView:
        """Start or recover a temporary browser-owned session. Set reset to replace it."""
        name, secure = cookie_policy(request)
        token, session = sandbox.open(request.cookies.get(name), body.reset)
        response.set_cookie(name, token, max_age=session.expires_in_seconds, secure=secure, httponly=True, samesite="strict")
        return session

    @application.post("/sandbox/runs", include_in_schema=False, responses=_SANDBOX_WRITES | _SANDBOX_OWNERSHIP)
    async def sandbox_start(body: SandboxHiringRequest, request: Request, sandbox: PublicSandbox) -> RunResponse:
        """Start the Bangalore Data Analyst or Texas Engineer scenario, or return the session's matching run."""
        return await sandbox.start(_sandbox_token(request), body)

    @application.get("/sandbox/runs/{run_id}", include_in_schema=False, responses=_SANDBOX_OWNERSHIP)
    async def sandbox_status(run_id: UUID, request: Request, sandbox: PublicSandbox) -> RunResponse:
        return await sandbox.service_for(_sandbox_token(request), run_id).status(run_id)

    @application.get("/sandbox/runs/{run_id}/pending", include_in_schema=False,
                     responses=_SANDBOX_OWNERSHIP | {409: {"description": "The run has no pending interaction."}})
    async def sandbox_pending(run_id: UUID, request: Request, sandbox: PublicSandbox) -> PendingResponse:
        return await sandbox.service_for(_sandbox_token(request), run_id).pending(run_id)

    @application.post("/sandbox/runs/{run_id}/resume", include_in_schema=False,
                      responses=_SANDBOX_WRITES | _SANDBOX_OWNERSHIP)
    async def sandbox_resume(run_id: UUID, body: ResumeRequest, request: Request, sandbox: PublicSandbox) -> RunResponse:
        return await sandbox.resume(_sandbox_token(request), run_id, body)

    @application.get("/sandbox/runs/{run_id}/report", include_in_schema=False, response_model=MarketReport,
                     responses=_SANDBOX_OWNERSHIP | {200: {"content": {"text/markdown": {}}},
                                                   409: {"description": "A validated report is not ready."}})
    async def sandbox_report(
        run_id: UUID, request: Request, sandbox: PublicSandbox, format: Literal["json", "markdown"] = "json",
        download: bool = False, version: Annotated[int | None, Query(ge=1)] = None,
    ) -> MarketReport | Response:
        brief = await sandbox.service_for(_sandbox_token(request), run_id).report(run_id, version)
        return _report_response(brief, format, download)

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
        return _report_response(brief, format, download)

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
        @application.get("/sandbox", include_in_schema=False)
        @application.get("/sandbox/research/{run_id}", include_in_schema=False)
        @application.get("/sandbox/research/{run_id}/report", include_in_schema=False)
        async def frontend() -> FileResponse:
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return application


app = create_app()
