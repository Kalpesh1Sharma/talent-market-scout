import asyncio
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator

from talent_market_scout.domain import EvidenceOrigin, JobPosting, PostedSalary, PostingQualityWarning, SalarySource
from talent_market_scout.jobs.base import (
    JobsConfigurationError,
    SearchQuery,
    SearchResult,
    SearchStopReason,
    UnsupportedCountryError,
)
from talent_market_scout.settings import Settings
from talent_market_scout.storage import RequestLedger, Reservation

ADZUNA_BASE_URL = "https://api.adzuna.com/v1/api/"
ADZUNA_COUNTRIES = frozenset(
    {
        "at", "au", "be", "br", "ca", "ch", "de", "es", "fr", "gb",
        "in", "it", "mx", "nl", "nz", "pl", "sg", "us", "za",
    }
)


class _Page(BaseModel):
    results: list[object]
    count: Annotated[int, Field(strict=True, ge=0)] | None = None


class _NamedValue(BaseModel):
    display_name: str | None = None
    area: list[str] | None = None

    @field_validator("display_name")
    @classmethod
    def normalize_empty_name(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class _AdzunaPosting(BaseModel):
    id: str
    title: str
    company: _NamedValue | None = None
    location: _NamedValue | None = None
    description: str | None = None
    created: str | None = None
    redirect_url: str | None = None
    contract_type: str | None = None
    contract_time: str | None = None
    salary_min: object = None
    salary_max: object = None
    salary_is_predicted: object = None

    def normalize(self, country: str, origin: EvidenceOrigin, collected_at: datetime) -> JobPosting:
        return JobPosting.model_validate(
            {
                "provider": "adzuna",
                "posting_id": self.id,
                "country": country,
                "origin": origin,
                "collected_at": collected_at,
                "title": self.title,
                "employer": self.company.display_name if self.company else None,
                "location": self.location.display_name if self.location else None,
                "location_hierarchy": [part for part in self.location.area or [] if part.strip()]
                if self.location else [],
                "description": self.description,
                "posted_at": self.created,
                "source_posted_at": self.created,
                "quality_warnings": [PostingQualityWarning.DESCRIPTION_SNIPPET] if self.description else [],
                "url": self.redirect_url,
                "salary": self._salary(),
                "employment_type": self.contract_type,
                "working_hours": self.contract_time,
            }
        )

    def _salary(self) -> PostedSalary | None:
        source = SalarySource.UNKNOWN
        if self.salary_is_predicted in ("1", 1):
            source = SalarySource.ESTIMATED
        elif self.salary_is_predicted in ("0", 0):
            source = SalarySource.DISCLOSED

        if self.salary_min is None and self.salary_max is None:
            return None
        try:
            return PostedSalary.model_validate(
                {"minimum": self.salary_min, "maximum": self.salary_max, "source": source}
            )
        except ValidationError:
            return None


class _AuthenticatedTransport(httpx.AsyncBaseTransport):
    """Add query credentials below HTTPX's request logger."""

    def __init__(
        self, transport: httpx.AsyncBaseTransport, app_id: SecretStr, app_key: SecretStr
    ) -> None:
        self._transport = transport
        self._app_id = app_id
        self._app_key = app_key

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        safe_url = request.url
        request.url = safe_url.copy_merge_params(
            {"app_id": self._app_id.get_secret_value(), "app_key": self._app_key.get_secret_value()}
        )
        try:
            return await self._transport.handle_async_request(request)
        finally:
            request.url = safe_url

    async def aclose(self) -> None:
        await self._transport.aclose()


def _http_stop_reason(status: int) -> SearchStopReason:
    if status == 429:
        return SearchStopReason.RATE_LIMITED
    if status in (401, 403, 410):
        return SearchStopReason.AUTH_ERROR
    if status >= 500:
        return SearchStopReason.SERVICE_ERROR
    return SearchStopReason.REQUEST_REJECTED


class AdzunaProvider:
    supported_countries = ADZUNA_COUNTRIES

    def __init__(
        self,
        settings: Settings,
        *,
        allow_live: bool = False,
        mock_transport: httpx.MockTransport | None = None,
        ledger: RequestLedger | None = None,
    ) -> None:
        if mock_transport is None and not allow_live:
            raise JobsConfigurationError("Live Adzuna access requires explicit opt-in.")
        if not settings.adzuna_app_id or not settings.adzuna_app_key:
            raise JobsConfigurationError("Set ADZUNA_APP_ID and ADZUNA_APP_KEY to use Adzuna.")

        self._settings = settings
        self._ledger = ledger
        if mock_transport is None and ledger is None:
            self._ledger = RequestLedger.from_settings(settings)
        self._requests_remaining = settings.adzuna_request_budget
        self._rate_limited = False
        self._origin = EvidenceOrigin.LIVE if mock_transport is None else EvidenceOrigin.MOCK
        base_transport = mock_transport or httpx.AsyncHTTPTransport(retries=0)
        self._client = httpx.AsyncClient(
            base_url=ADZUNA_BASE_URL,
            headers={"Accept": "application/json"},
            timeout=settings.adzuna_timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=_AuthenticatedTransport(
                base_transport, settings.adzuna_app_id, settings.adzuna_app_key
            ),
        )

    async def __aenter__(self) -> "AdzunaProvider":
        if self._ledger is not None:
            try:
                await self._ledger.initialize()
            except BaseException:
                await self._client.aclose()
                raise
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._client.aclose()

    async def _reserve(self, run_id: str, key: str, page: int) -> Reservation:
        if self._ledger is not None:
            return await self._ledger.reserve(run_id, key, page)
        if not self._requests_remaining:
            return Reservation.EXHAUSTED
        self._requests_remaining -= 1
        return Reservation.ACCEPTED

    async def search(
        self, query: SearchQuery, *, run_id: str | None = None, request_limit: int | None = None
    ) -> SearchResult:
        country = query.location.country
        if country not in self.supported_countries:
            raise UnsupportedCountryError(f"Adzuna does not document support for country '{country}'.")

        page_size = self._settings.adzuna_page_size

        params: dict[str, str | int] = {
            "what": query.keywords,
            "results_per_page": page_size,
            "content-type": "application/json",
        }
        if query.location.locality is not None:
            params["where"] = query.location.locality
        if query.max_days_old is not None:
            params["max_days_old"] = query.max_days_old

        run_id = run_id or uuid4().hex
        key = hashlib.sha256(json.dumps([country, params], sort_keys=True).encode()).hexdigest()
        max_pages = self._settings.adzuna_max_requests_per_search
        if request_limit is not None:
            max_pages = min(max_pages, request_limit)
        result = SearchResult(
            provider="adzuna",
            origin=self._origin,
            stop_reason=SearchStopReason.BUDGET_EXHAUSTED,
            requests_used=0,
            requests_remaining=self._requests_remaining,
        )
        rows_seen = 0
        for page_number in range(1, max_pages + 1):
            if self._rate_limited:
                result.stop_reason = SearchStopReason.RATE_LIMITED
                break
            reservation = await self._reserve(run_id, key, page_number)
            if reservation is Reservation.RATE_LIMITED:
                result.stop_reason = SearchStopReason.RATE_LIMITED
                break
            if reservation is Reservation.ALREADY_ATTEMPTED:
                result.stop_reason = SearchStopReason.ALREADY_ATTEMPTED
                break
            if reservation is Reservation.EXHAUSTED:
                break

            result.requests_used += 1
            result.http_status = None
            try:
                async with asyncio.timeout(self._settings.adzuna_timeout_seconds):
                    response = await self._client.get(f"jobs/{country}/search/{page_number}", params=params)
            except (TimeoutError, httpx.TimeoutException):
                result.stop_reason = SearchStopReason.TIMEOUT
                break
            except httpx.RequestError:
                result.stop_reason = SearchStopReason.NETWORK_ERROR
                break

            result.http_status = response.status_code
            if response.status_code != 200:
                result.stop_reason = _http_stop_reason(response.status_code)
                if result.stop_reason is SearchStopReason.RATE_LIMITED:
                    if self._ledger is not None:
                        await self._ledger.set_rate_limit(True)
                    else:
                        self._rate_limited = True
                break

            try:
                page = _Page.model_validate(response.json(parse_float=Decimal))
            except ValueError:
                result.stop_reason = SearchStopReason.INVALID_RESPONSE
                break

            if page.count is not None:
                result.reported_count = page.count
            rows_seen += len(page.results)
            collected_at = datetime.now(UTC)
            for row in page.results:
                try:
                    ad = _AdzunaPosting.model_validate(row)
                    posting = ad.normalize(country, self._origin, collected_at)
                except ValidationError:
                    result.invalid_postings += 1
                    continue
                result.postings.append(posting)
                if len(result.postings) == query.limit:
                    break

            if len(result.postings) == query.limit:
                result.stop_reason = SearchStopReason.TARGET_REACHED
                break
            if not page.results:
                result.stop_reason = SearchStopReason.SOURCE_EXHAUSTED
                break
            exhausted = (
                rows_seen >= result.reported_count
                if result.reported_count is not None
                else len(page.results) < page_size
            )
            if exhausted:
                result.stop_reason = SearchStopReason.SOURCE_EXHAUSTED
                break

        if self._ledger is not None:
            budget = await self._ledger.status(run_id)
            result.requests_remaining = min(budget.remaining, budget.run_remaining)
        else:
            result.requests_remaining = self._requests_remaining
        return result
