from typing import Literal, NotRequired, TypedDict

from pydantic import AwareDatetime, Field, NonNegativeInt

from talent_market_scout.domain import (
    AnalysisResult,
    ClarificationRound,
    DomainModel,
    HiringRequest,
    JobPosting,
    MarketBrief,
    NonBlank,
    SearchPlan,
)
from talent_market_scout.jobs.base import SearchOutcome

MAX_SEARCH_BROADENING_RETRIES = 2


class RetryCounters(DomainModel):
    search_broadening: int = Field(default=0, ge=0, le=MAX_SEARCH_BROADENING_RETRIES)
    model: NonNegativeInt = 0


class RunMetadata(DomainModel):
    run_id: NonBlank
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    status: Literal["running", "awaiting_clarification", "completed", "partial", "failed"] = "running"
    provider_requests: NonNegativeInt = 0
    notes: list[NonBlank] = Field(default_factory=list)


class ScoutState(TypedDict):
    """State channels for the Phase 2 LangGraph StateGraph."""

    request: HiringRequest
    run: RunMetadata
    clarification_history: NotRequired[list[ClarificationRound]]
    resolved_request: NotRequired[HiringRequest]
    search_plan: NotRequired[SearchPlan]
    retries: NotRequired[RetryCounters]
    search_outcomes: NotRequired[list[SearchOutcome]]
    postings: NotRequired[list[JobPosting]]
    analysis: NotRequired[AnalysisResult]
    brief: NotRequired[MarketBrief]
