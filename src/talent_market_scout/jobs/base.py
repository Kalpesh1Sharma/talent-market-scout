from enum import StrEnum
from typing import Protocol

from pydantic import Field, NonNegativeInt, PositiveInt

from talent_market_scout.domain import DomainModel, EvidenceOrigin, JobPosting, NonBlank, SearchLocation


class SearchQuery(DomainModel):
    keywords: NonBlank
    location: SearchLocation
    max_days_old: PositiveInt | None = None
    limit: PositiveInt


class SearchStopReason(StrEnum):
    TARGET_REACHED = "target_reached"
    SOURCE_EXHAUSTED = "source_exhausted"
    BUDGET_EXHAUSTED = "budget_exhausted"
    ALREADY_ATTEMPTED = "already_attempted"
    RATE_LIMITED = "rate_limited"
    AUTH_ERROR = "auth_error"
    REQUEST_REJECTED = "request_rejected"
    TIMEOUT = "timeout"
    NETWORK_ERROR = "network_error"
    SERVICE_ERROR = "service_error"
    INVALID_RESPONSE = "invalid_response"


class SearchOutcome(DomainModel):
    provider: NonBlank
    origin: EvidenceOrigin
    stop_reason: SearchStopReason
    requests_used: NonNegativeInt
    requests_remaining: NonNegativeInt
    invalid_postings: NonNegativeInt = 0
    reported_count: NonNegativeInt | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)


class SearchResult(SearchOutcome):
    postings: list[JobPosting] = Field(default_factory=list)

    def outcome(self) -> SearchOutcome:
        return SearchOutcome.model_validate(self.model_dump(exclude={"postings"}))


class JobsConfigurationError(ValueError):
    """Provider configuration or live access is missing."""


class UnsupportedCountryError(ValueError):
    """The selected provider does not serve the requested market."""


class JobsProvider(Protocol):
    @property
    def supported_countries(self) -> frozenset[str]: ...

    async def search(
        self, query: SearchQuery, *, run_id: str | None = None, request_limit: int | None = None
    ) -> SearchResult:
        """Collect up to the limit, retaining partial results and respecting the page request cap."""
        ...
