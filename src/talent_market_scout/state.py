from enum import StrEnum
from typing import Annotated, Literal, NotRequired, Self, TypedDict

from pydantic import AwareDatetime, Field, NonNegativeInt, PositiveInt, model_validator

from talent_market_scout.domain import (
    AnalysisResult,
    ClarificationAnswer,
    ClarificationQuestion,
    ClarificationRound,
    DateRange,
    DomainModel,
    HiringRequest,
    JobPosting,
    MarketBrief,
    NonBlank,
    PostingQualityWarning,
    SearchPlan,
    SearchLocation,
)
from talent_market_scout.jobs.base import SearchOutcome, SearchQuery

MAX_SEARCH_BROADENING_RETRIES = 2


class RetryCounters(DomainModel):
    search_broadening: int = Field(default=0, ge=0, le=MAX_SEARCH_BROADENING_RETRIES)
    model: NonNegativeInt = 0


class RunStatus(StrEnum):
    RUNNING = "running"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    AWAITING_APPROVAL = "awaiting_approval"
    COLLECTION_COMPLETE = "collection_complete"
    PARTIAL = "partial"
    INSUFFICIENT_INPUT = "insufficient_input"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    CANCELLED = "cancelled"
    FAILED = "failed"


class FailureCode(StrEnum):
    MODEL_UNAVAILABLE = "model_unavailable"
    INVALID_MODEL_RESPONSE = "invalid_model_response"
    SEMANTIC_VALIDATION_FAILED = "semantic_validation_failed"
    INSUFFICIENT_INPUT = "insufficient_input"
    PROVIDER_FAILURE = "provider_failure"


class RunFailure(DomainModel):
    code: FailureCode
    message: NonBlank


class RunMetadata(DomainModel):
    run_id: NonBlank
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    status: RunStatus = RunStatus.RUNNING
    provider_requests: NonNegativeInt = 0
    notes: list[NonBlank] = Field(default_factory=list)


class ClarificationInteraction(DomainModel):
    type: Literal["clarification"] = "clarification"
    questions: list[ClarificationQuestion] = Field(min_length=1, max_length=3)
    reason: NonBlank
    request: HiringRequest


class ApprovalInteraction(DomainModel):
    type: Literal["plan_approval"] = "plan_approval"
    plan: SearchPlan


PendingInteraction = Annotated[
    ClarificationInteraction | ApprovalInteraction, Field(discriminator="type")
]


class ClarificationReply(DomainModel):
    type: Literal["clarification"] = "clarification"
    answers: list[ClarificationAnswer] = Field(default_factory=list, max_length=3)


class PlanEdits(DomainModel):
    title_variants: list[NonBlank] | None = Field(default=None, min_length=1, max_length=6)
    date_range: DateRange | None = None
    target_posting_count: PositiveInt | None = None


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    EDIT = "edit"
    CANCEL = "cancel"


class ApprovalReply(DomainModel):
    type: Literal["plan_approval"] = "plan_approval"
    decision: ApprovalDecision
    edits: PlanEdits | None = None

    @model_validator(mode="after")
    def check_edits(self) -> Self:
        if self.decision is ApprovalDecision.EDIT:
            if self.edits is None or not self.edits.model_dump(exclude_none=True):
                raise ValueError("An edit requires at least one permitted field")
        elif self.edits is not None:
            raise ValueError("Edits require the edit decision")
        return self


ResumeReply = Annotated[ClarificationReply | ApprovalReply, Field(discriminator="type")]


class SearchAttempt(DomainModel):
    query: SearchQuery
    outcome: SearchOutcome
    collected: NonNegativeInt
    broadening_round: NonNegativeInt = 0


class PlanRevision(DomainModel):
    reason: NonBlank
    plan: SearchPlan


class ExclusionReason(StrEnum):
    ROLE = "role"
    GEOGRAPHY = "geography"
    RECENCY = "recency"
    FUTURE_TIMESTAMP = "future_timestamp"
    SENIORITY = "seniority"
    EMPLOYMENT = "employment"
    WORK_ARRANGEMENT = "work_arrangement"
    SKILLS = "required_skills"


class DuplicateReason(StrEnum):
    PROVIDER_ID = "provider_id"
    POSTING_URL = "posting_url"
    REQUISITION_ID = "requisition_id"


class CollectionStats(DomainModel):
    raw: NonNegativeInt = 0
    invalid_upstream: NonNegativeInt = 0
    duplicates: NonNegativeInt = 0
    irrelevant: NonNegativeInt = 0
    retained: NonNegativeInt = 0
    exclusions: dict[ExclusionReason, NonNegativeInt] = Field(default_factory=dict)
    duplicate_reasons: dict[DuplicateReason, NonNegativeInt] = Field(default_factory=dict)
    suspected_duplicates: NonNegativeInt = 0
    quality_warnings: dict[PostingQualityWarning, NonNegativeInt] = Field(default_factory=dict)


class ModelOutcome(StrEnum):
    SUCCESS = "success"
    PARTIAL_ACCEPTANCE = "partial_acceptance"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    PROVIDER_ERROR = "provider_error"
    INVALID_RESPONSE = "invalid_response"
    SEMANTIC_VALIDATION_FAILED = "semantic_validation_failed"


class DiagnosticCategory(StrEnum):
    PROVIDER = "provider"
    STRUCTURED_PARSE = "structured_parse"
    SCHEMA_VALIDATION = "schema_validation"
    SCOPE_VALIDATION = "scope_validation"
    TOOL_VALIDATION = "tool_validation"


class ModelDiagnostic(DomainModel):
    category: DiagnosticCategory
    code: NonBlank
    field_path: NonBlank | None = None


class ModelAttempt(DomainModel):
    operation: Literal["assessment", "planning", "select_tool"]
    provider: Literal["gemini", "groq"]
    outcome: ModelOutcome
    http_status: int | None = Field(default=None, ge=100, le=599)
    diagnostics: list[ModelDiagnostic] = Field(default_factory=list, max_length=6)


class PlanningOutcome(StrEnum):
    MODEL_PLAN = "model_plan"
    PARTIAL_VARIANT_ACCEPTANCE = "partial_variant_acceptance"
    DETERMINISTIC_FALLBACK = "deterministic_fallback"


class ScoutState(TypedDict):
    """Checkpointed channels. Changes replace complete values."""

    request: HiringRequest
    run: NotRequired[RunMetadata]
    clarification_history: NotRequired[list[ClarificationRound]]
    resolved_request: NotRequired[HiringRequest]
    resolved_location: NotRequired[SearchLocation]
    assumptions: NotRequired[list[NonBlank]]
    warnings: NotRequired[list[NonBlank]]
    interaction: NotRequired[PendingInteraction | None]
    require_approval: NotRequired[bool]
    clarification_limit: NotRequired[PositiveInt]
    original_plan: NotRequired[SearchPlan]
    planning_outcome: NotRequired[PlanningOutcome]
    approved_plan: NotRequired[SearchPlan]
    approval: NotRequired[ApprovalDecision]
    search_plan: NotRequired[SearchPlan]
    revisions: NotRequired[list[PlanRevision]]
    retries: NotRequired[RetryCounters]
    attempts: NotRequired[list[SearchAttempt]]
    model_attempts: NotRequired[list[ModelAttempt]]
    raw_postings: NotRequired[list[JobPosting]]
    postings: NotRequired[list[JobPosting]]
    collection: NotRequired[CollectionStats]
    collection_sufficient: NotRequired[bool]
    failure: NotRequired[RunFailure]
    analysis: NotRequired[AnalysisResult]
    brief: NotRequired[MarketBrief]
