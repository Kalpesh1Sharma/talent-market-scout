from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from enum import Enum
from pathlib import Path
from uuid import UUID, uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command, StateSnapshot
import aiosqlite
from pydantic import Field

from talent_market_scout import analysis_models, domain, state
from talent_market_scout.analysis_graph import MarketWorkflow, can_analyze
from talent_market_scout.analysis_models import AnalysisRequest, MarketAnalysis, RegenerationRequest
from talent_market_scout.domain import ClarificationRound, DomainModel, HiringRequest, JobPosting, SearchPlan
from talent_market_scout.graph import ScoutWorkflow, utc_now
from talent_market_scout.jobs import base
from talent_market_scout.jobs.base import JobsProvider
from talent_market_scout.llms import ModelRunner
from talent_market_scout.settings import Settings
from talent_market_scout.state import (
    ApprovalDecision, ApprovalReply, ClarificationInteraction, ClarificationReply, CollectionStats,
    MarketReport, ModelAttempt, PendingInteraction, PlanRevision, PlanningOutcome, ReportStatus, ResumeReply,
    RetryCounters, RunFailure, RunMetadata, RunStatus, ScoutState, SearchAttempt,
)
from talent_market_scout.storage import RunClaims, sqlite_connection


class PendingResponse(DomainModel):
    interaction_id: str
    interaction: PendingInteraction


class ResumeRequest(DomainModel):
    interaction_id: domain.NonBlank
    reply: ResumeReply


class RunResponse(DomainModel):
    thread_id: UUID
    run: RunMetadata
    request: HiringRequest
    resolved_request: HiringRequest | None = None
    clarification_history: list[ClarificationRound] = Field(default_factory=list)
    pending: PendingResponse | None = None
    original_plan: SearchPlan | None = None
    planning_outcome: PlanningOutcome | None = None
    approved_plan: SearchPlan | None = None
    active_plan: SearchPlan | None = None
    approval: ApprovalDecision | None = None
    revisions: list[PlanRevision] = Field(default_factory=list)
    retries: RetryCounters = Field(default_factory=RetryCounters)
    collection: CollectionStats = Field(default_factory=CollectionStats)
    collection_sufficient: bool | None = None
    search_attempts: list[SearchAttempt] = Field(default_factory=list)
    model_attempts: list[ModelAttempt] = Field(default_factory=list)
    report_status: ReportStatus | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    failure: RunFailure | None = None


class PostingsResponse(DomainModel):
    run_id: UUID
    collection: CollectionStats
    postings: list[JobPosting] = Field(default_factory=list)


class AnalysisResponse(DomainModel):
    run_id: UUID
    report_status: ReportStatus
    analysis: MarketAnalysis | None = None
    model_attempts: list[ModelAttempt] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    report_version: int | None = None
    generated_at: datetime | None = None


class RunNotFoundError(LookupError):
    pass


class ResumeConflictError(RuntimeError):
    pass


class InvalidResumeError(ValueError):
    pass


def _checkpoint_serializer() -> JsonPlusSerializer:
    allowed = []
    for module in (domain, state, base, analysis_models):
        allowed.extend(
            (module.__name__, item.__name__)
            for item in vars(module).values()
            if isinstance(item, type) and item.__module__ == module.__name__ and issubclass(item, (DomainModel, Enum))
        )
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)


def _require_report(values: ScoutState, *, include_empty: bool) -> None:
    status = values.get("report_status")
    if status is ReportStatus.READY or (include_empty and status is ReportStatus.NO_EVIDENCE):
        return
    if status is not None:
        message = {
            ReportStatus.PROCESSING: "Market analysis is still processing.",
            ReportStatus.NO_EVIDENCE: "This run has no retained posting evidence for a report.",
            ReportStatus.FAILED: "Market report validation failed.",
        }[status]
        raise ResumeConflictError(message)
    messages = {
        RunStatus.RUNNING: "Collection is still processing.",
        RunStatus.CANCELLED: "This run was cancelled.",
        RunStatus.AWAITING_CLARIFICATION: "This run is awaiting clarification.",
        RunStatus.AWAITING_APPROVAL: "This run is awaiting plan approval.",
    }
    raise ResumeConflictError(messages.get(values["run"].status, "No report is available for this run."))


class ReportService:
    """Read run evidence without opening a writable collection connection."""

    def __init__(self, settings: Settings, models: ModelRunner, clock: Callable[[], datetime]):
        self.settings = settings
        self.workflow = MarketWorkflow(settings, models, clock)

    @staticmethod
    async def _read(path: Path, run_id: UUID) -> ScoutState | None:
        if not path.is_file():
            return None
        uri = path.resolve().as_uri() + "?mode=ro"
        async with aiosqlite.connect(uri, uri=True, timeout=10) as db:
            async with db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'") as cursor:
                if await cursor.fetchone() is None:
                    return None
            saver = AsyncSqliteSaver(db, serde=_checkpoint_serializer())
            # The stored schema already exists. Avoid setup's write-oriented pragmas.
            saver.is_setup = True
            checkpoint = await saver.aget_tuple(ScoutService.config(run_id))
        if checkpoint is None or "run" not in checkpoint.checkpoint["channel_values"]:
            return None
        return checkpoint.checkpoint["channel_values"]

    async def _source(self, run_id: UUID) -> ScoutState:
        source = await self._read(self.settings.scout_db_path, run_id)
        if source is None:
            raise RunNotFoundError("Scout run not found.")
        return source

    async def _published_thread(self, run_id: UUID, version: int | None) -> UUID | None:
        path = self.settings.scout_reports_db_path
        if not path.is_file() or version == 1:
            return None
        async with aiosqlite.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10) as db:
            async with db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='published_reports'"
            ) as cursor:
                if await cursor.fetchone() is None:
                    return None
            async with db.execute(
                """SELECT checkpoint_thread_id FROM published_reports
                   WHERE run_id = ? AND (? IS NULL OR version = ?) ORDER BY version DESC LIMIT 1""",
                (str(run_id), version, version),
            ) as cursor:
                row = await cursor.fetchone()
                return UUID(row[0]) if row else None

    async def _current(self, run_id: UUID, version: int | None = None) -> ScoutState:
        thread = await self._published_thread(run_id, version)
        if thread is not None:
            values = await self._read(self.settings.scout_reports_db_path, thread)
            if values is not None and values.get("report_status") is ReportStatus.READY:
                return values
            raise ResumeConflictError("The published report could not be loaded.")
        if version is not None and version > 1:
            raise RunNotFoundError("Report version not found.")
        return await self._read(self.settings.scout_reports_db_path, run_id) or await self._source(run_id)

    @staticmethod
    def _view(run_id: UUID, values: ScoutState) -> AnalysisResponse:
        analysis = values.get("analysis")
        brief = values.get("brief")
        warnings = list(values.get("report_warnings", []))
        if analysis is not None and analysis.partial:
            warnings.append("Skill analysis is partial. Some retained postings could not be analyzed.")
        return AnalysisResponse(
            run_id=run_id, report_status=values["report_status"], analysis=analysis,
            model_attempts=values.get("analysis_model_attempts", []), warnings=warnings,
            report_version=brief.version if brief else None, generated_at=brief.generated_at if brief else None,
        )

    async def analysis(self, run_id: UUID) -> AnalysisResponse:
        values = await self._current(run_id)
        _require_report(values, include_empty=True)
        return self._view(run_id, values)

    async def report(self, run_id: UUID, version: int | None = None) -> MarketReport:
        values = await self._current(run_id, version)
        _require_report(values, include_empty=False)
        return values["brief"]

    def _output_path(self) -> Path:
        path = self.settings.scout_reports_db_path.resolve()
        for protected in (self.settings.scout_db_path.resolve(), self.settings.scout_budget_path.resolve()):
            if path == protected or (path.is_file() and protected.is_file() and path.samefile(protected)):
                raise ResumeConflictError("The report database must be separate from collection and budget databases.")
        return path

    @staticmethod
    def _copy_source(source: ScoutState) -> dict:
        return {
            key: source[key] for key in (
                "request", "run", "postings", "resolved_request", "clarification_history",
                "original_plan", "search_plan", "revisions", "collection", "collection_sufficient",
                "attempts", "failure", "assumptions", "warnings",
            ) if key in source
        }

    async def analyze_saved(self, run_id: UUID, options: AnalysisRequest) -> AnalysisResponse:
        source = await self._source(run_id)
        if source.get("report_status") is ReportStatus.PROCESSING:
            _require_report(source, include_empty=False)
        if not can_analyze(source):
            _require_report(source, include_empty=False)
            raise ResumeConflictError("This run has no eligible collection to analyze.")
        path = self._output_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        claims = RunClaims(path)
        await claims.initialize()
        async with claims.claim(str(run_id)), sqlite_connection(path) as db:
            saver = AsyncSqliteSaver(db, serde=_checkpoint_serializer())
            await saver.setup()
            graph = self.workflow.compile_analysis_only(saver)
            config = ScoutService.config(run_id)
            existing = await graph.aget_state(config)
            if existing.values:
                if existing.values.get("analysis_request") != options:
                    raise ResumeConflictError("Saved analysis already exists with different options.")
                if not existing.next:
                    return self._view(run_id, existing.values)
                await graph.ainvoke(None, config, durability="sync")
            else:
                await graph.ainvoke(
                    self._copy_source(source) | {"analysis_request": options, "report_status": ReportStatus.PROCESSING},
                    config, durability="sync",
                )
            return self._view(run_id, (await graph.aget_state(config)).values)

    async def regenerate(self, run_id: UUID, options: RegenerationRequest) -> AnalysisResponse:
        source = await self._source(run_id)
        if not can_analyze(source) or source.get("report_status") is ReportStatus.PROCESSING:
            raise ResumeConflictError("This run has no finished collection eligible for regeneration.")
        path = self._output_path()
        claims = RunClaims(path)
        await claims.initialize()
        async with claims.claim(str(run_id)), sqlite_connection(path) as db:
            current = await self._current(run_id)
            _require_report(current, include_empty=False)
            previous = current["brief"]
            saver = AsyncSqliteSaver(db, serde=_checkpoint_serializer())
            await saver.setup()
            graph = self.workflow.compile_analysis_only(saver)
            thread = uuid4()
            config = ScoutService.config(thread)
            version = previous.version + 1
            initial = self._copy_source(source) | {
                "analysis_request": current.get("analysis_request") or AnalysisRequest(),
                "report_status": ReportStatus.PROCESSING,
                "report_version": version,
            }
            if options.retry_failed_skills:
                initial["prior_skill_batches"] = current.get("skill_batches", [])
            await graph.ainvoke(initial, config, durability="sync")
            generated = (await graph.aget_state(config)).values
            if generated.get("report_status") is not ReportStatus.READY or "brief" not in generated:
                raise ResumeConflictError("Regeneration did not produce a validated report. The previous version is available.")
            if generated["analysis"].skills.analyzed_postings < previous.analysis.skills.analyzed_postings:
                raise ResumeConflictError("Regeneration reduced skill coverage. The previous version is available.")
            await db.execute("""
                CREATE TABLE IF NOT EXISTS published_reports (
                    run_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    checkpoint_thread_id TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, version)
                )
            """)
            await db.execute(
                "INSERT INTO published_reports VALUES (?, ?, ?, ?)",
                (str(run_id), version, str(thread), generated["brief"].generated_at.isoformat()),
            )
            await db.commit()
            return self._view(run_id, generated)


class ScoutService:
    def __init__(
        self, workflow: ScoutWorkflow, saver: BaseCheckpointSaver,
        claim: Callable[[str], AbstractAsyncContextManager[None]], *, recursion_limit: int = 64,
    ):
        self.workflow = workflow
        self.graph = workflow.compile(saver)
        self.claim = claim
        self.recursion_limit = recursion_limit

    @staticmethod
    def config(run_id: UUID) -> RunnableConfig:
        return {"configurable": {"thread_id": str(run_id)}, "recursion_limit": 64}

    def _run_config(self, run_id: UUID) -> RunnableConfig:
        return self.config(run_id) | {"recursion_limit": self.recursion_limit}

    async def _snapshot(self, run_id: UUID) -> StateSnapshot:
        snapshot = await self.graph.aget_state(self.config(run_id))
        if "run" not in snapshot.values:
            raise RunNotFoundError("Scout run not found.")
        return snapshot

    @staticmethod
    def _pending(snapshot: StateSnapshot) -> PendingResponse | None:
        if not snapshot.interrupts:
            return None
        interaction = snapshot.interrupts[0]
        return PendingResponse(interaction_id=interaction.id, interaction=interaction.value)

    def _view(self, run_id: UUID, snapshot: StateSnapshot) -> RunResponse:
        values = snapshot.values
        return RunResponse(
            thread_id=run_id, run=values["run"], request=values["request"],
            resolved_request=values.get("resolved_request"), pending=self._pending(snapshot),
            clarification_history=values.get("clarification_history", []),
            original_plan=values.get("original_plan"), planning_outcome=values.get("planning_outcome"),
            approved_plan=values.get("approved_plan"),
            active_plan=values.get("search_plan"), approval=values.get("approval"),
            revisions=values.get("revisions", []), retries=values.get("retries", RetryCounters()),
            collection=values.get("collection", CollectionStats()),
            collection_sufficient=values.get("collection_sufficient"), search_attempts=values.get("attempts", []),
            model_attempts=values.get("model_attempts", []), assumptions=values.get("assumptions", []),
            warnings=values.get("warnings", []), failure=values.get("failure"), report_status=values.get("report_status"),
        )

    async def start(self, request: HiringRequest) -> RunResponse:
        run_id = uuid4()
        initial: ScoutState = {
            "request": request,
            "run": RunMetadata(run_id=str(run_id), started_at=self.workflow.clock()),
        }
        async with self.claim(str(run_id)):
            await self.graph.ainvoke(initial, self._run_config(run_id), durability="sync")
            return self._view(run_id, await self._snapshot(run_id))

    async def status(self, run_id: UUID) -> RunResponse:
        return self._view(run_id, await self._snapshot(run_id))

    async def pending(self, run_id: UUID) -> PendingResponse:
        pending = self._pending(await self._snapshot(run_id))
        if pending is None:
            raise ResumeConflictError("This run has no pending interaction.")
        return pending

    async def resume(self, run_id: UUID, request: ResumeRequest) -> RunResponse:
        async with self.claim(str(run_id)):
            snapshot = await self._snapshot(run_id)
            pending = self._pending(snapshot)
            if pending is None or request.interaction_id != pending.interaction_id:
                raise ResumeConflictError("The interaction is no longer current.")
            interaction = pending.interaction
            reply = request.reply
            if reply.type != interaction.type:
                raise InvalidResumeError("Reply type does not match the pending interaction.")
            if isinstance(interaction, ClarificationInteraction) and isinstance(reply, ClarificationReply):
                try:
                    ClarificationRound(questions=interaction.questions, answers=reply.answers)
                except ValueError as error:
                    raise InvalidResumeError("Answers must reference distinct question IDs in this interaction.") from error
            if isinstance(reply, ApprovalReply) and reply.decision is ApprovalDecision.EDIT:
                try:
                    self.workflow.edited_plan(snapshot.values, reply)
                except ValueError as error:
                    raise InvalidResumeError("The proposed edits violate the scope or search limits.") from error
            await self.graph.ainvoke(
                Command(resume={pending.interaction_id: reply.model_dump(mode="json")}),
                self._run_config(run_id), durability="sync",
            )
            return self._view(run_id, await self._snapshot(run_id))

    async def postings(self, run_id: UUID) -> PostingsResponse:
        values = (await self._snapshot(run_id)).values
        return PostingsResponse(
            run_id=run_id, collection=values.get("collection", CollectionStats()), postings=values.get("postings", []),
        )

    async def report(self, run_id: UUID, version: int | None = None) -> MarketReport:
        values = (await self._snapshot(run_id)).values
        _require_report(values, include_empty=False)
        report = values["brief"]
        if version is not None and report.version != version:
            raise RunNotFoundError("Report version not found.")
        return report


@asynccontextmanager
async def open_scout_service(
    settings: Settings, models: ModelRunner, provider: JobsProvider,
    *, clock: Callable[[], datetime] = utc_now,
) -> AsyncIterator[ScoutService]:
    path = settings.scout_db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    claims = RunClaims(path)
    await claims.initialize()
    async with sqlite_connection(path) as db:
        saver = AsyncSqliteSaver(db, serde=_checkpoint_serializer())
        await saver.setup()
        yield ScoutService(ScoutWorkflow(settings, models, provider, clock), saver, claims.claim)
