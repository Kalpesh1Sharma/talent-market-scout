from enum import StrEnum
from typing import Annotated, Literal, NotRequired, Self, TypedDict

from pydantic import AwareDatetime, Field, NonNegativeInt, PositiveInt, model_validator

from talent_market_scout.analysis_models import (
    AnalysisRequest, CompensationAnalysis, DemandAnalysis, EvidenceQuality, MarketAnalysis,
    SkillBatchResult, SkillFrequency,
)
from talent_market_scout.domain import (
    ClarificationAnswer,
    ClarificationQuestion,
    ClarificationRound,
    DateRange,
    DomainModel,
    HiringRequest,
    JobPosting,
    Confidence,
    HiringOutlook,
    Insight,
    NonBlank,
    PostingQualityWarning,
    SearchPlan,
    SearchLocation,
    SalaryAmount,
    CurrencyCode,
    SalaryPeriod,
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
    AUTHENTICATION = "authentication_failed"
    QUOTA_EXHAUSTED = "quota_exhausted"
    UNSUPPORTED_SCHEMA = "unsupported_schema"
    UNSUPPORTED_CONFIGURATION = "unsupported_configuration"
    RESPONSE_TRUNCATED = "response_truncated"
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
    operation: Literal["assessment", "planning", "select_tool", "skills", "report"]
    provider: Literal["gemini", "groq", "sandbox"]
    outcome: ModelOutcome
    http_status: int | None = Field(default=None, ge=100, le=599)
    diagnostics: list[ModelDiagnostic] = Field(default_factory=list, max_length=6)
    batch_id: NonBlank | None = None


class PlanningOutcome(StrEnum):
    MODEL_PLAN = "model_plan"
    PARTIAL_VARIANT_ACCEPTANCE = "partial_variant_acceptance"
    DETERMINISTIC_FALLBACK = "deterministic_fallback"


class ReportStatus(StrEnum):
    PROCESSING = "processing"
    READY = "ready"
    NO_EVIDENCE = "no_evidence"
    FAILED = "failed"


class ReportSource(StrEnum):
    MODEL_SELECTION = "model_selection"
    DETERMINISTIC_FALLBACK = "deterministic_fallback"
    DETERMINISTIC_SANDBOX = "deterministic_sandbox"


class ReportNotes(DomainModel):
    collection_status: RunStatus
    collection_failure: RunFailure | None
    original_request: HiringRequest
    resolved_request: HiringRequest | None
    clarification_history: list[ClarificationRound]
    original_plan: SearchPlan | None
    revisions: list[PlanRevision]
    collection: CollectionStats
    search_attempts: list[SearchAttempt]
    assumptions: list[NonBlank]
    warnings: list[NonBlank]
    limitations: list[NonBlank]
    executed_search_summary: NonBlank | None = None


class RecommendedSalary(DomainModel):
    lower: SalaryAmount
    upper: SalaryAmount
    currency: CurrencyCode
    period: SalaryPeriod
    sample_size: PositiveInt


class ReportDraft(DomainModel):
    summary_metrics: list[NonBlank] = Field(min_length=1, max_length=2)
    insight_metrics: list[NonBlank] = Field(min_length=1, max_length=5)
    recommendation_ids: list[NonBlank] = Field(min_length=1, max_length=3)


class MarketReport(DomainModel):
    run_id: NonBlank
    generated_at: AwareDatetime
    version: PositiveInt = 1
    source: ReportSource
    search_plan: SearchPlan
    executive_summary: list[NonBlank] = Field(min_length=2, max_length=3)
    insights: list[Insight] = Field(min_length=1)
    analysis: MarketAnalysis
    recommended_title: NonBlank
    recommended_title_reason: NonBlank | None = None
    salary_recommendation: RecommendedSalary | None
    salary_recommendation_reason: NonBlank
    priority_skills: list[SkillFrequency]
    recommendations: list[NonBlank]
    hiring_outlook: HiringOutlook
    hiring_outlook_confidence: Confidence
    hiring_outlook_reason: NonBlank
    run_notes: ReportNotes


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
    analysis_model_attempts: NotRequired[list[ModelAttempt]]
    raw_postings: NotRequired[list[JobPosting]]
    postings: NotRequired[list[JobPosting]]
    collection: NotRequired[CollectionStats]
    collection_sufficient: NotRequired[bool]
    failure: NotRequired[RunFailure]
    analysis_request: NotRequired[AnalysisRequest]
    report_status: NotRequired[ReportStatus]
    report_created_at: NotRequired[AwareDatetime]
    report_version: NotRequired[PositiveInt]
    report_draft: NotRequired[ReportDraft]
    report_warnings: NotRequired[list[NonBlank]]
    evidence_quality: NotRequired[EvidenceQuality]
    demand_analysis: NotRequired[DemandAnalysis]
    compensation_analysis: NotRequired[CompensationAnalysis]
    skill_batches: NotRequired[list[SkillBatchResult]]
    prior_skill_batches: NotRequired[list[SkillBatchResult]]
    analysis: NotRequired[MarketAnalysis]
    brief: NotRequired[MarketReport]
