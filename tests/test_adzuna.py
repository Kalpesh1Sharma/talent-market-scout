import asyncio
import logging
from decimal import Decimal

import httpx
import pytest

from talent_market_scout.domain import EvidenceOrigin, SalarySource, SearchLocation
from talent_market_scout.jobs.adzuna import AdzunaProvider
from talent_market_scout.jobs.base import (
    JobsConfigurationError,
    SearchQuery,
    SearchStopReason,
    UnsupportedCountryError,
)
from talent_market_scout.settings import Settings

pytestmark = pytest.mark.asyncio


def settings(**overrides) -> Settings:
    return Settings(
        _env_file=None,
        **{
            "adzuna_app_id": "fixture-adzuna-app",
            "adzuna_app_key": "fixture-adzuna-key",
            "adzuna_request_budget": 25,
            "adzuna_max_requests_per_search": 5,
            "adzuna_timeout_seconds": 1,
            "adzuna_page_size": 2,
            **overrides,
        },
    )


def query(country: str = "IN", limit: int = 5) -> SearchQuery:
    return SearchQuery(
        keywords="Data engineer",
        location=SearchLocation(country=country, locality="Bengaluru"),
        max_days_old=30,
        limit=limit,
    )


def job(job_id: str, **fields) -> dict:
    return {"id": job_id, "title": "Fixture Engineer", **fields}


async def test_pagination_maps_fields_and_keeps_credentials_out_of_logs(caplog):
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.adzuna.com"
        assert request.url.params["app_id"] == "fixture-adzuna-app"
        assert request.url.params["app_key"] == "fixture-adzuna-key"
        assert request.url.params["what"] == "Data engineer"
        assert request.url.params["where"] == "Bengaluru"
        assert request.url.params["results_per_page"] == "2"
        assert request.url.params["max_days_old"] == "30"
        assert request.url.params["content-type"] == "application/json"
        assert "sort_by" not in request.url.params
        assert "sort_dir" not in request.url.params
        assert request.headers["Accept"] == "application/json"
        if request.url.path == "/v1/api/jobs/in/search/1":
            rows = [
                job(
                    "one",
                    company={"display_name": " Fixture Ltd "},
                    location={"display_name": "Bengaluru"},
                    created="2026-12-10T09:30:00Z",
                    redirect_url="https://example.invalid/one",
                    salary_min=50000.25,
                    salary_is_predicted="0",
                ),
                job("two", salary_min=62000, salary_is_predicted=1),
            ]
        else:
            assert request.url.path == "/v1/api/jobs/in/search/2"
            rows = [job("three")]
        return httpx.Response(200, json={"count": 3, "results": rows})

    with caplog.at_level(logging.INFO, logger="httpx"):
        async with AdzunaProvider(settings(), mock_transport=httpx.MockTransport(respond)) as provider:
            result = await provider.search(query())

    assert result.stop_reason is SearchStopReason.SOURCE_EXHAUSTED
    assert result.requests_used == 2
    assert result.requests_remaining == 23
    assert result.outcome().reported_count == 3
    first, second, third = result.postings
    assert first.posting_id == "one"
    assert first.employer == "Fixture Ltd"
    assert first.posted_at is not None
    assert first.salary.minimum == Decimal("50000.25")
    assert first.salary.source is SalarySource.DISCLOSED
    assert first.salary.period is first.salary.currency is None
    assert second.salary.source is SalarySource.ESTIMATED
    assert third.salary is None
    assert result.origin is EvidenceOrigin.MOCK
    assert all(posting.origin is EvidenceOrigin.MOCK for posting in result.postings)
    assert "HTTP Request:" in caplog.text
    assert "fixture-adzuna-app" not in caplog.text
    assert "fixture-adzuna-key" not in caplog.text


async def test_target_reached_uses_only_one_page():
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/1")
        assert request.url.params["results_per_page"] == "2"
        return httpx.Response(
            200,
            json={"count": 10, "results": [job("one"), job("two")]},
        )

    async with AdzunaProvider(settings(), mock_transport=httpx.MockTransport(respond)) as provider:
        result = await provider.search(query(limit=1))
    assert result.stop_reason is SearchStopReason.TARGET_REACHED
    assert result.requests_used == 1


async def test_request_budgets_hold_across_concurrent_searches():
    async def respond(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        return httpx.Response(200, json={"count": 10, "results": [job("one"), job("two")]})

    config = settings(adzuna_request_budget=2, adzuna_max_requests_per_search=1)
    async with AdzunaProvider(config, mock_transport=httpx.MockTransport(respond)) as provider:
        first, second = await asyncio.gather(provider.search(query()), provider.search(query()))
        third = await provider.search(query())

    assert [result.requests_used for result in (first, second, third)] == [1, 1, 0]
    assert third.requests_remaining == 0
    assert all(result.stop_reason is SearchStopReason.BUDGET_EXHAUSTED for result in (first, second, third))
    assert len(first.postings) == len(second.postings) == 2


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (400, SearchStopReason.REQUEST_REJECTED),
        (410, SearchStopReason.AUTH_ERROR),
        (429, SearchStopReason.RATE_LIMITED),
        (503, SearchStopReason.SERVICE_ERROR),
    ],
)
async def test_http_failure_keeps_partial_results_without_returning_error_body(status, reason):
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/1"):
            return httpx.Response(200, json={"results": [job("one"), job("two")]})
        return httpx.Response(status, text="fixture private upstream diagnostic")

    async with AdzunaProvider(settings(), mock_transport=httpx.MockTransport(respond)) as provider:
        result = await provider.search(query())
        if status == 429:
            blocked = await provider.search(query())
            assert blocked.requests_used == 0
            assert blocked.stop_reason is SearchStopReason.RATE_LIMITED

    assert result.stop_reason is reason
    assert [posting.posting_id for posting in result.postings] == ["one", "two"]
    assert result.http_status == status
    assert result.requests_used == 2
    assert "fixture private upstream diagnostic" not in result.model_dump_json()


@pytest.mark.parametrize(
    ("error", "reason"),
    [(httpx.ConnectError, SearchStopReason.NETWORK_ERROR), (httpx.ReadTimeout, SearchStopReason.TIMEOUT)],
)
async def test_transport_errors_debit_budget(error, reason):
    def respond(request: httpx.Request) -> httpx.Response:
        raise error("fixture transport diagnostic", request=request)

    async with AdzunaProvider(settings(), mock_transport=httpx.MockTransport(respond)) as provider:
        result = await provider.search(query())

    assert result.stop_reason is reason
    assert result.requests_remaining == 24
    assert result.postings == []


async def test_wall_clock_timeout_cancels_slow_request():
    async def respond(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(10)
        pytest.fail("The request should have timed out")

    config = settings(adzuna_timeout_seconds=0.01)
    async with AdzunaProvider(config, mock_transport=httpx.MockTransport(respond)) as provider:
        result = await provider.search(query())
    assert result.stop_reason is SearchStopReason.TIMEOUT
    assert result.requests_used == 1


@pytest.mark.parametrize("body", [b"not JSON", b'{"results": {}}', b'{"count": 0}'])
async def test_invalid_response_envelope(body):
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    async with AdzunaProvider(settings(), mock_transport=httpx.MockTransport(respond)) as provider:
        result = await provider.search(query())
    assert result.stop_reason is SearchStopReason.INVALID_RESPONSE


async def test_invalid_row_and_invalid_salary_preserve_usable_postings():
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"count": 2, "results": [{"title": "Missing id"}, job("two", salary_min="invalid")]},
        )

    async with AdzunaProvider(settings(), mock_transport=httpx.MockTransport(respond)) as provider:
        result = await provider.search(query())
    assert result.stop_reason is SearchStopReason.SOURCE_EXHAUSTED
    assert result.invalid_postings == 1
    assert len(result.postings) == 1
    assert result.postings[0].salary is None


async def test_live_guard_and_rejects_unsupported_market_without_request():
    def unexpected_request(request: httpx.Request) -> httpx.Response:
        pytest.fail("No request should be sent")

    with pytest.raises(JobsConfigurationError, match="opt-in"):
        AdzunaProvider(settings())
    async with AdzunaProvider(
        settings(), mock_transport=httpx.MockTransport(unexpected_request)
    ) as provider:
        with pytest.raises(UnsupportedCountryError, match="country 'jp'"):
            await provider.search(query(country="jp"))
