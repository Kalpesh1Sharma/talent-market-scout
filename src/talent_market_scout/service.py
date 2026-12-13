from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from enum import Enum
from uuid import UUID, uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command, StateSnapshot
from pydantic import Field

from talent_market_scout import domain, state
from talent_market_scout.domain import ClarificationRound, DomainModel, HiringRequest, JobPosting, SearchPlan
from talent_market_scout.graph import ScoutWorkflow, utc_now
from talent_market_scout.jobs import base
from talent_market_scout.jobs.base import JobsProvider
from talent_market_scout.llms import ModelRunner
from talent_market_scout.settings import Settings
from talent_market_scout.state import (
    ApprovalDecision, ApprovalReply, ClarificationInteraction, ClarificationReply, CollectionStats,
    ModelAttempt, PendingInteraction, PlanRevision, PlanningOutcome, ResumeReply, RetryCounters, RunFailure, RunMetadata,
    ScoutState, SearchAttempt,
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
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    failure: RunFailure | None = None


class PostingsResponse(DomainModel):
    run_id: UUID
    collection: CollectionStats
    postings: list[JobPosting] = Field(default_factory=list)


class RunNotFoundError(LookupError):
    pass


class ResumeConflictError(RuntimeError):
    pass


class InvalidResumeError(ValueError):
    pass


def _checkpoint_serializer() -> JsonPlusSerializer:
    allowed = []
    for module in (domain, state, base):
        allowed.extend(
            (module.__name__, item.__name__)
            for item in vars(module).values()
            if isinstance(item, type) and item.__module__ == module.__name__ and issubclass(item, (DomainModel, Enum))
        )
    return JsonPlusSerializer(allowed_msgpack_modules=allowed)


class ScoutService:
    def __init__(self, workflow: ScoutWorkflow, saver: AsyncSqliteSaver, claims: RunClaims):
        self.workflow = workflow
        self.graph = workflow.compile(saver)
        self.claims = claims

    @staticmethod
    def config(run_id: UUID) -> RunnableConfig:
        return {"configurable": {"thread_id": str(run_id)}, "recursion_limit": 64}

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
            warnings=values.get("warnings", []), failure=values.get("failure"),
        )

    async def start(self, request: HiringRequest) -> RunResponse:
        run_id = uuid4()
        initial: ScoutState = {
            "request": request,
            "run": RunMetadata(run_id=str(run_id), started_at=self.workflow.clock()),
        }
        async with self.claims.claim(str(run_id)):
            await self.graph.ainvoke(initial, self.config(run_id), durability="sync")
            return self._view(run_id, await self._snapshot(run_id))

    async def status(self, run_id: UUID) -> RunResponse:
        return self._view(run_id, await self._snapshot(run_id))

    async def pending(self, run_id: UUID) -> PendingResponse:
        pending = self._pending(await self._snapshot(run_id))
        if pending is None:
            raise ResumeConflictError("This run has no pending interaction.")
        return pending

    async def resume(self, run_id: UUID, request: ResumeRequest) -> RunResponse:
        async with self.claims.claim(str(run_id)):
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
                self.config(run_id), durability="sync",
            )
            return self._view(run_id, await self._snapshot(run_id))

    async def postings(self, run_id: UUID) -> PostingsResponse:
        values = (await self._snapshot(run_id)).values
        return PostingsResponse(
            run_id=run_id, collection=values.get("collection", CollectionStats()), postings=values.get("postings", []),
        )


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
        yield ScoutService(ScoutWorkflow(settings, models, provider, clock), saver, claims)
