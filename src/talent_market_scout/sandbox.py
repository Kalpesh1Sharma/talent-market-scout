"""Bounded, browser-owned sandbox sessions. All graph state stays in memory."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
import logging
import math
import re
from secrets import token_urlsafe
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException, Request
from langgraph.checkpoint.memory import InMemorySaver
from langsmith import tracing_context
from pydantic import StringConstraints
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from talent_market_scout.domain import DomainModel, HiringRequest
from talent_market_scout.graph import ScoutWorkflow
from talent_market_scout.llms import ModelRunner
from talent_market_scout.sandbox_adapters import SandboxChat, SyntheticJobs
from talent_market_scout.scope import normalize
from talent_market_scout.service import InvalidResumeError, ResumeConflictError, ResumeRequest, RunResponse, ScoutService, _checkpoint_serializer
from talent_market_scout.settings import Settings
from talent_market_scout.state import ApprovalDecision, ApprovalReply, ClarificationReply

SESSION_SECONDS = 900
MAX_SESSIONS = 24
MAX_EXECUTIONS = 2
EXECUTION_SECONDS = 10
BODY_BYTES = 4096
BODY_SECONDS = 5
EXPIRED = "This sandbox session expired or the service restarted. Start a new demo."
UNSUPPORTED = "Choose Data Analyst in Bangalore, India, or Engineer in Texas, USA. The sandbox only has fictional evidence for those scenarios."
_SANDBOX_RESUME = re.compile(r"/sandbox/runs/[0-9a-fA-F-]{36}/resume\Z")
logger = logging.getLogger(__name__)


def sandbox_write(method: str, path: str) -> bool:
    return method == "POST" and (path in {"/sandbox/session", "/sandbox/runs"} or bool(_SANDBOX_RESUME.fullmatch(path)))


class SandboxBodyLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not sandbox_write(scope["method"], scope["path"]):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
            await JSONResponse({"detail": "Submit sandbox requests from the Scout workspace."}, 403)(scope, receive, send)
            return
        if headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            await JSONResponse({"detail": "Sandbox requests require application/json."}, 415)(scope, receive, send)
            return

        body = bytearray()
        try:
            async with asyncio.timeout(BODY_SECONDS):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > BODY_BYTES:
                        await JSONResponse({"detail": "Sandbox requests are limited to 4 KiB."}, 413)(scope, receive, send)
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await JSONResponse({"detail": "The sandbox request body took too long to arrive."}, 408)(scope, receive, send)
            return

        async def replay() -> Message:
            if buffered:
                return {"type": "http.request", "body": buffered.pop()}
            return await receive()

        buffered = [bytes(body)]
        await self.app(scope, replay, send)


class SessionRequest(DomainModel):
    reset: bool = False


class SessionView(DomainModel):
    expires_in_seconds: int
    run_id: UUID | None = None


class SandboxHiringRequest(DomainModel):
    role: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    location: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

    def resolved_scenario(self) -> HiringRequest:
        role, place = normalize(self.role), normalize(self.location)
        if role == "data analyst" and place in {"bangalore india", "bengaluru india", "bangalore in", "bengaluru in"}:
            return HiringRequest(role="Data Analyst", location="Bangalore, India", reporting_currency="INR")
        if role == "engineer" and place in {"texas usa", "texas us", "texas united states"}:
            return HiringRequest(role="Engineer", location="Texas, USA", reporting_currency="USD")
        raise HTTPException(422, UNSUPPORTED)


@dataclass
class Session:
    expires_at: float
    service: ScoutService | None = None
    request: HiringRequest | None = None
    run_id: UUID | None = None
    busy: bool = False


def cookie_policy(request: Request) -> tuple[str, bool]:
    secure = request.url.scheme == "https" or request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
    return ("__Host-scout-sandbox" if secure else "scout-sandbox"), secure


class Sandbox:
    def __init__(self, clock: Callable[[], datetime], *, timer: Callable[[], float] = monotonic):
        self.clock = clock
        self.timer = timer
        self.sessions: dict[str, Session] = {}
        self.executing = 0

    def prune(self) -> None:
        now = self.timer()
        for token, session in tuple(self.sessions.items()):
            if now >= session.expires_at and not session.busy:
                del self.sessions[token]

    async def reap(self) -> None:
        while True:
            await asyncio.sleep(30)
            self.prune()

    def open(self, token: str | None, reset: bool) -> tuple[str, SessionView]:
        self.prune()
        session = self.sessions.get(token) if token else None
        if session is not None and self.timer() >= session.expires_at:
            session = None
        if reset and session:
            if session.busy:
                raise HTTPException(409, "This sandbox run is already processing a response.")
            del self.sessions[token]
            session = None
        if session is None:
            if len(self.sessions) >= MAX_SESSIONS:
                raise HTTPException(429, "The sandbox is full. Try again in a few minutes.", headers={"Retry-After": "30"})
            token = token_urlsafe(32)
            session = self.sessions[token] = Session(self.timer() + SESSION_SECONDS)
        assert token is not None
        return token, SessionView(expires_in_seconds=math.ceil(session.expires_at - self.timer()), run_id=session.run_id)

    def owned(self, token: str | None) -> Session:
        self.prune()
        session = self.sessions.get(token) if token else None
        if session is None or self.timer() >= session.expires_at:
            raise HTTPException(410, EXPIRED)
        return session

    def service_for(self, token: str | None, run_id: UUID) -> ScoutService:
        session = self.owned(token)
        if session.run_id != run_id or session.service is None:
            raise HTTPException(404, "Sandbox run not found.")
        return session.service

    def _check_slot(self, session: Session) -> None:
        if session.busy:
            raise HTTPException(409, "This sandbox run is already processing a response.")
        if self.executing >= MAX_EXECUTIONS:
            raise HTTPException(429, "The sandbox is busy. Try again in a moment.", headers={"Retry-After": "2"})

    @asynccontextmanager
    async def _claim(self, session: Session) -> AsyncIterator[None]:
        self._check_slot(session)
        session.busy = True
        self.executing += 1
        try:
            with tracing_context(enabled=False):
                async with asyncio.timeout(EXECUTION_SECONDS):
                    yield
        except TimeoutError:
            session.expires_at = 0
            raise HTTPException(503, "Sandbox execution timed out. Start a new demo.") from None
        except asyncio.CancelledError:
            session.expires_at = 0
            raise
        except (InvalidResumeError, ResumeConflictError):
            raise
        except Exception:
            session.expires_at = 0
            logger.exception("Sandbox graph execution failed.")
            raise HTTPException(503, "Sandbox execution stopped unexpectedly. Start a new demo.") from None
        finally:
            session.busy = False
            self.executing -= 1
            self.prune()

    async def start(self, token: str | None, request: SandboxHiringRequest) -> RunResponse:
        session = self.owned(token)
        hiring = request.resolved_scenario()
        if session.run_id is not None and session.service is not None:
            if session.request != hiring:
                raise HTTPException(409, "This browser already has a sandbox run. Start a new demo to change the scenario.")
            return await session.service.status(session.run_id)
        if session.service is None:
            self._check_slot(session)
            config = Settings.model_construct(
                scout_public_demo=True, scout_public_sandbox=True,
                scout_require_approval=True, scout_target_postings=25, scout_min_postings=12,
                scout_max_queries=1, scout_tool_rounds=1, scout_max_clarifications=2,
                scout_initial_recency_days=30, scout_max_recency_days=30,
                scout_skill_batch_size=8, scout_skill_concurrency=1, scout_skill_split_depth=0,
            )
            workflow = ScoutWorkflow(config, ModelRunner((("sandbox", SandboxChat()),), timeout=2, retries=0),
                                     SyntheticJobs(self.clock()), self.clock)
            session.service = ScoutService(
                workflow, InMemorySaver(serde=_checkpoint_serializer()),
                lambda _run_id: self._claim(session), recursion_limit=32,
            )
        run = await session.service.start(hiring)
        session.request, session.run_id = hiring, run.thread_id
        return run

    async def resume(self, token: str | None, run_id: UUID, body: ResumeRequest) -> RunResponse:
        service = self.service_for(token, run_id)
        reply = body.reply
        if isinstance(reply, ApprovalReply) and reply.decision is ApprovalDecision.EDIT:
            raise HTTPException(422, "Sandbox plans use fixed fixture scope. Approve or cancel the search.")
        if isinstance(reply, ClarificationReply) and any(answer.answer != "Mechanical Engineer" for answer in reply.answers):
            raise HTTPException(422, "Choose Mechanical Engineer to use the available Texas fixture.")
        return await service.resume(run_id, body)
