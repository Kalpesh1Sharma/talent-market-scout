from datetime import date
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, NonNegativeInt, PositiveInt, model_validator

from talent_market_scout.domain import (
    Confidence, CurrencyCode, DomainModel, EvidenceCounts, NonBlank, PostingCount, SalaryAmount, SalaryPeriod,
)

Ratio = Annotated[float, Field(ge=0, le=1)]


class RecencyWindow(DomainModel):
    days: PositiveInt
    count: NonNegativeInt | None


class DemandAnalysis(DomainModel):
    unique_postings: NonNegativeInt
    valid_recency: NonNegativeInt
    missing_dates: NonNegativeInt
    future_dates: NonNegativeInt
    outside_search_window: NonNegativeInt
    recency: list[RecencyWindow]
    known_employer_postings: NonNegativeInt
    distinct_employers: NonNegativeInt
    employers: list[PostingCount]
    titles: list[PostingCount]
    seniority: list[PostingCount]
    geography: list[PostingCount]


class ExchangeRate(DomainModel):
    base: CurrencyCode
    quote: CurrencyCode
    rate: SalaryAmount
    as_of: date
    source: NonBlank = Field(max_length=160)


class AnalysisRequest(DomainModel):
    exchange_rates: list[ExchangeRate] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def validate_exchange_rates(self) -> Self:
        pairs = {(rate.base, rate.quote, rate.as_of) for rate in self.exchange_rates}
        if len(pairs) != len(self.exchange_rates) or any(rate.base == rate.quote for rate in self.exchange_rates):
            raise ValueError("Provide at most one direct rate per currency pair and date")
        return self


class RegenerationRequest(DomainModel):
    retry_failed_skills: bool = True


class CompensationAnalysis(DomainModel):
    disclosed_count: NonNegativeInt
    estimated_count: NonNegativeInt
    unknown_count: NonNegativeInt
    disclosure_rate: Ratio | None
    comparable_count: NonNegativeInt
    currency: CurrencyCode | None
    period: SalaryPeriod | None
    median: SalaryAmount | None
    p25: SalaryAmount | None
    p75: SalaryAmount | None
    exclusions: dict[str, NonNegativeInt]
    rates_used: list[ExchangeRate]
    seniority_bias_possible: bool
    disclosed_seniority: list[PostingCount] = Field(default_factory=list)
    comparable_seniority: list[PostingCount] = Field(default_factory=list)
    disclosed_seniority_unknown: NonNegativeInt = 0
    assumptions: list[NonBlank]


class SkillRequirement(StrEnum):
    REQUIRED = "required"
    PREFERRED = "preferred"


class SkillEvidence(DomainModel):
    provider: NonBlank
    posting_id: NonBlank
    skill: NonBlank
    quote: NonBlank
    requirement: SkillRequirement | None = None


class SkillBatchResult(DomainModel):
    batch_id: NonBlank
    submitted: NonNegativeInt
    analyzed_posting_ids: list[NonBlank] = Field(default_factory=list)
    evidence: list[SkillEvidence] = Field(default_factory=list)
    rejected_mentions: NonNegativeInt = 0
    failure: str | None = None
    submitted_posting_ids: list[NonBlank] = Field(default_factory=list)
    parent_batch_id: NonBlank | None = None
    retry_scheduled: bool = False


class SkillCategory(StrEnum):
    TECHNOLOGY = "technology"
    CAPABILITY = "technical_capability"
    DOMAIN = "domain_knowledge"
    GENERIC = "generic"
    UNCLASSIFIED = "unclassified"


class SkillFrequency(DomainModel):
    skill: NonBlank
    postings: PositiveInt
    required: NonNegativeInt
    preferred: NonNegativeInt
    category: SkillCategory = SkillCategory.UNCLASSIFIED
    contextual_evidence: NonNegativeInt = 0


class SkillPostingOutcome(DomainModel):
    provider: NonBlank
    posting_id: NonBlank
    status: Literal["analyzed", "failed", "no_usable_description"]
    batch_id: NonBlank | None = None
    failure: NonBlank | None = None


class SkillAnalysis(DomainModel):
    total_postings: NonNegativeInt
    eligible_postings: NonNegativeInt
    analyzed_postings: NonNegativeInt
    failed_batches: list[NonBlank] = Field(default_factory=list)
    batch_failure_reasons: dict[NonBlank, NonBlank] = Field(default_factory=dict)
    rejected_mentions: NonNegativeInt = 0
    multi_requirement_postings: NonNegativeInt = 0
    frequencies: list[SkillFrequency] = Field(default_factory=list)
    posting_outcomes: list[SkillPostingOutcome] = Field(default_factory=list)


class EvidenceQuality(DomainModel):
    reference_at: AwareDatetime
    provenance: EvidenceCounts
    collection_sufficient: bool | None
    provider_failure: bool
    possible_duplicates: NonNegativeInt
    historical_possible_duplicates: NonNegativeInt | None = None
    analysis_duplicate_pairs: NonNegativeInt = 0
    analysis_confirmed_duplicate_postings: NonNegativeInt = 0
    description_postings: NonNegativeInt
    snippet_postings: NonNegativeInt
    recency_coverage: Ratio = 0
    salary_disclosure_coverage: Ratio = 0
    comparable_salary_coverage: Ratio = 0
    skill_coverage: Ratio = 0
    geography_coverage: Ratio = 0
    seniority_coverage: Ratio = 0
    demand_confidence: Confidence = Confidence.LOW
    salary_confidence: Confidence = Confidence.LOW
    skill_confidence: Confidence = Confidence.LOW


class MarketAnalysis(DomainModel):
    demand: DemandAnalysis
    compensation: CompensationAnalysis
    skills: SkillAnalysis
    quality: EvidenceQuality
    partial: bool = False
