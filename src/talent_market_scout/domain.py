from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    field_serializer,
    field_validator,
    model_validator,
)

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
CountryCode = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[a-zA-Z]{2}$")
]
CurrencyCode = Annotated[
    str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[a-zA-Z]{3}$")
]
SalaryAmount = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
POSTING_TIMESTAMP_TOLERANCE = timedelta(hours=6)


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkArrangement(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ON_SITE = "on_site"


class HiringPreferences(DomainModel):
    seniority: NonBlank | None = None
    work_arrangement: WorkArrangement | None = None
    employment_type: NonBlank | None = None
    required_skills: list[NonBlank] = Field(default_factory=list)
    notes: NonBlank | None = None


class HiringRequest(DomainModel):
    role: NonBlank
    location: NonBlank | None = None
    preferences: HiringPreferences = Field(default_factory=HiringPreferences)
    reporting_currency: CurrencyCode | None = None


class ClarificationQuestion(DomainModel):
    id: NonBlank
    question: NonBlank
    choices: list[NonBlank] = Field(default_factory=list, max_length=6)


class ClarificationAnswer(DomainModel):
    question_id: NonBlank
    answer: NonBlank


class ClarificationRound(DomainModel):
    questions: list[ClarificationQuestion] = Field(min_length=1, max_length=3)
    answers: list[ClarificationAnswer] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def check_question_ids(self) -> Self:
        question_ids = {question.id for question in self.questions}
        answer_ids = {answer.question_id for answer in self.answers}
        if len(question_ids) != len(self.questions):
            raise ValueError("question IDs must be unique")
        if len(answer_ids) != len(self.answers) or not answer_ids <= question_ids:
            raise ValueError("answers must refer to distinct questions in this round")
        return self


class SearchLocation(DomainModel):
    country: CountryCode
    locality: NonBlank | None = None


class DateRange(DomainModel):
    start: date
    end: date

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.start > self.end:
            raise ValueError("start must be on or before end")
        return self


class SearchPlan(DomainModel):
    title_variants: list[NonBlank] = Field(min_length=1)
    location: SearchLocation
    date_range: DateRange
    target_posting_count: PositiveInt
    primary_role: NonBlank | None = None
    preferences: HiringPreferences = Field(default_factory=HiringPreferences)
    assumptions: list[NonBlank] = Field(default_factory=list)
    rationale: NonBlank | None = None

    @model_validator(mode="after")
    def check_distinct_titles(self) -> Self:
        titles = {" ".join(title.casefold().split()) for title in self.title_variants}
        if len(titles) != len(self.title_variants):
            raise ValueError("title variants must be distinct")
        return self


class EvidenceOrigin(StrEnum):
    LIVE = "live"
    CACHED = "cached"
    MOCK = "mock"


class SalaryPeriod(StrEnum):
    HOUR = "hour"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"


class SalarySource(StrEnum):
    DISCLOSED = "disclosed"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


class PostedSalary(DomainModel):
    minimum: SalaryAmount | None = None
    maximum: SalaryAmount | None = None
    currency: CurrencyCode | None = None
    period: SalaryPeriod | None = None
    source: SalarySource = SalarySource.UNKNOWN

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if self.minimum is None and self.maximum is None:
            raise ValueError("at least one salary bound is required")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum salary must not exceed maximum salary")
        return self


class PostingQualityWarning(StrEnum):
    DESCRIPTION_SNIPPET = "description_snippet"
    FUTURE_POSTED_AT = "future_posted_at"
    SUSPICIOUS_FUTURE_POSTED_AT = "suspicious_future_posted_at"
    POSSIBLE_DUPLICATE = "possible_duplicate"


class JobPosting(DomainModel):
    provider: NonBlank
    posting_id: NonBlank
    country: CountryCode
    origin: EvidenceOrigin
    collected_at: AwareDatetime
    title: NonBlank
    employer: NonBlank | None = None
    location: NonBlank | None = None
    location_hierarchy: list[NonBlank] = Field(default_factory=list)
    description: str | None = None
    posted_at: AwareDatetime | None = None
    source_posted_at: str | None = None
    url: HttpUrl | None = None
    salary: PostedSalary | None = None
    employment_type: NonBlank | None = None
    working_hours: NonBlank | None = None
    work_arrangement: WorkArrangement | None = None
    quality_warnings: list[PostingQualityWarning] = Field(default_factory=list)

    @field_validator("posted_at", "collected_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None

    @property
    def timestamp_warning(self) -> PostingQualityWarning | None:
        if self.posted_at is None or self.posted_at <= self.collected_at:
            return None
        if self.posted_at - self.collected_at > POSTING_TIMESTAMP_TOLERANCE:
            return PostingQualityWarning.SUSPICIOUS_FUTURE_POSTED_AT
        return PostingQualityWarning.FUTURE_POSTED_AT

    @property
    def recency_posted_at(self) -> datetime | None:
        """Timestamp eligible for recency metrics."""
        return self.posted_at if self.timestamp_warning is None else None

    @model_validator(mode="after")
    def record_quality_warnings(self) -> Self:
        warning = self.timestamp_warning
        if warning is not None and warning not in self.quality_warnings:
            self.quality_warnings = [*self.quality_warnings, warning]
        return self

    @field_serializer("url", when_used="unless-none")
    def serialize_url(self, value: HttpUrl) -> str:
        return str(value)


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Insight(DomainModel):
    statement: NonBlank
    confidence: Confidence
    evidence_count: PositiveInt
    posting_ids: list[NonBlank] = Field(default_factory=list)
    metric_id: NonBlank | None = None
    denominator: PositiveInt | None = None


class EvidenceCounts(DomainModel):
    live: NonNegativeInt = 0
    cached: NonNegativeInt = 0
    mock: NonNegativeInt = 0


class PostingCount(DomainModel):
    label: NonBlank
    count: PositiveInt


class CompensationSummary(DomainModel):
    disclosed_count: NonNegativeInt
    comparable_count: NonNegativeInt
    disclosure_rate: Annotated[float, Field(ge=0, le=1)] | None = None
    currency: CurrencyCode | None = None
    period: SalaryPeriod | None = None
    median: SalaryAmount | None = None
    p25: SalaryAmount | None = None
    p75: SalaryAmount | None = None

    @model_validator(mode="after")
    def check_summary(self) -> Self:
        if self.comparable_count > self.disclosed_count:
            raise ValueError("comparable salaries must be a subset of disclosed salaries")
        if self.comparable_count:
            if self.currency is None or self.period is None:
                raise ValueError("comparable salary statistics require a currency and period")
            if self.p25 is None or self.median is None or self.p75 is None:
                raise ValueError("comparable salary statistics require all three quantiles")
            if not self.p25 <= self.median <= self.p75:
                raise ValueError("salary quantiles must be in ascending order")
        elif any(value is not None for value in (self.p25, self.median, self.p75)):
            raise ValueError("salary quantiles require comparable observations")
        return self


class AnalysisResult(DomainModel):
    evidence: EvidenceCounts
    employers: list[PostingCount] = Field(default_factory=list)
    recency: list[PostingCount] = Field(default_factory=list)
    skills: list[PostingCount] = Field(default_factory=list)
    compensation: CompensationSummary | None = None


class HiringOutlook(StrEnum):
    FAVOURABLE = "Favourable"
    COMPETITIVE = "Competitive"
    HARD_TO_FILL = "Hard to fill"


class MarketBrief(DomainModel):
    hiring_request: HiringRequest
    search_plan: SearchPlan
    generated_at: AwareDatetime
    summary: NonBlank
    insights: list[Insight] = Field(default_factory=list)
    analysis: AnalysisResult
    recommendations: list[NonBlank] = Field(default_factory=list)
    hiring_outlook: HiringOutlook | None = None
    hiring_outlook_reason: NonBlank
    run_notes: list[NonBlank] = Field(default_factory=list)
