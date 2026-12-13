import asyncio
import json

import httpx
import pytest
from langchain_core.messages import AIMessage

from conftest import ai_call, fixture_job, normal_policy
from talent_market_scout.storage import RequestLedger, Reservation
from test_phase2_workflow import start

pytestmark = pytest.mark.asyncio


async def test_atomic_reservations_and_idempotent_baseline(tmp_path):
    path = tmp_path / "budget.sqlite3"
    ledger = RequestLedger(path, allowance=9, historical=4, per_run=3)
    await ledger.initialize()
    await ledger.initialize()
    assert (await ledger.status()).remaining == 5
    result = await asyncio.gather(*[
        ledger.reserve(f"run-{i % 2}", f"query-{i}", 1) for i in range(16)
    ])
    assert result.count(Reservation.ACCEPTED) == 5
    recreated = RequestLedger(path, allowance=9, historical=7, per_run=3)
    await recreated.initialize()
    assert (await recreated.status()).historical == 4
    assert (await recreated.status()).remaining == 0
    first = await recreated.status("run-0")
    second = await recreated.status("run-1")
    assert sorted([first.run_attempted, second.run_attempted]) == [2, 3]


async def test_same_query_page_cannot_be_reserved_twice(tmp_path):
    ledger = RequestLedger(tmp_path / "db.sqlite3", allowance=25, historical=4, per_run=6)
    await ledger.initialize()
    assert await ledger.reserve("run", "query", 1) is Reservation.ACCEPTED
    assert await ledger.reserve("run", "query", 1) is Reservation.ALREADY_ATTEMPTED
    assert (await ledger.status("run")).run_attempted == 1


async def test_budget_persists_across_application_and_provider_recreation(mock_scout):
    scenario = mock_scout(adzuna_request_budget=5)
    async with scenario.client() as client:
        first = await start(client)
        assert first["run"]["provider_requests"] == 1
        first_status = first["search_attempts"][0]["outcome"]["http_status"]
        assert first_status == 200
    async with scenario.client() as client:
        second = await start(client)
        assert second["run"]["provider_requests"] == 0
        assert second["search_attempts"][0]["outcome"]["stop_reason"] == "budget_exhausted"
        assert second["retries"]["search_broadening"] == 0
        assert len(scenario.requests) == 1
        assert (await scenario.ledger.status()).remaining == 0


async def test_rate_limit_latch_survives_provider_recreation(mock_scout):
    scenario = mock_scout(transport=lambda request: httpx.Response(429))
    async with scenario.client() as client:
        first = await start(client)
        assert first["search_attempts"][0]["outcome"]["stop_reason"] == "rate_limited"
        assert first["run"]["provider_requests"] == 1
    async with scenario.client() as client:
        second = await start(client)
        assert second["run"]["provider_requests"] == 0
        assert second["run"]["status"] == "failed"
        assert second["retries"]["search_broadening"] == 0
        budget = await scenario.ledger.status()
        assert budget.rate_limited and budget.remaining == 20
        assert len(scenario.requests) == 1


async def test_timed_out_attempts_are_not_refunded(mock_scout):
    def timeout(request):
        raise httpx.ReadTimeout("fixture failure", request=request)

    scenario = mock_scout(transport=timeout, adzuna_run_request_budget=2)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "failed"
        assert run["run"]["provider_requests"] == 2
        assert all(item["outcome"]["stop_reason"] == "timeout" for item in run["search_attempts"])
        budget = await scenario.ledger.status(run["thread_id"])
        assert (budget.attempted, budget.run_remaining, budget.remaining) == (2, 0, 19)


async def test_gemini_content_blocks_are_validated_and_can_succeed(mock_scout):
    def blocks(name, data, messages):
        result = normal_policy(name, data, messages)
        if isinstance(result, dict):
            return AIMessage(content=[{"type": "text", "text": json.dumps(result)}])
        return result

    scenario = mock_scout(policy=blocks)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "collection_complete"
        assert {item["provider"] for item in run["model_attempts"]} == {"gemini"}


async def test_bounded_model_retries_before_groq_fallback(mock_scout):
    def timeout(name, data, messages):
        raise httpx.ReadTimeout("fixture unrecoverable provider diagnostic")

    scenario = mock_scout(policy=timeout, fallback=normal_policy, llm_max_retries=1)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "collection_complete"
        assert len(scenario.requests) == 1
        outcomes = [(item["provider"], item["outcome"]) for item in run["model_attempts"]]
        assert outcomes == [("gemini", "timeout"), ("gemini", "timeout"), ("groq", "success")] * 3
        assert "fixture unrecoverable" not in json.dumps(run)


async def test_duplicate_tool_call_triggers_fallback_without_replay(mock_scout):
    def primary(name, data, messages):
        if name == "SearchPlanDraft":
            return normal_policy(name, data, messages) | {"title_variants": ["Data Analyst", "BI Analyst"]}
        if name == "search_jobs" and data["authorized_queries"][0]["keywords"] == "BI Analyst":
            return ai_call(name, data["authorized_queries"][0] | {"keywords": "Data Analyst"})
        return normal_policy(name, data, messages)

    def sparse(request):
        job_id = 1 if request.url.params["what"] == "Data Analyst" else 2
        return httpx.Response(200, json={"count": 1, "results": [fixture_job(job_id)]})

    scenario = mock_scout(policy=primary, fallback=normal_policy, transport=sparse)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "collection_complete"
        assert [row[1] for row in scenario.requests] == ["Data Analyst", "BI Analyst"]
        assert [(item["provider"], item["outcome"]) for item in run["model_attempts"]][-2:] == [
            ("gemini", "invalid_response"), ("groq", "success"),
        ]
        assert run["collection"]["retained"] == 2


async def test_invalid_tool_arguments_never_reach_provider(mock_scout):
    def invalid(name, data, messages):
        if name == "search_jobs":
            return ai_call(name, {"keywords": "Software Engineer", "limit": -1})
        return normal_policy(name, data, messages)

    scenario = mock_scout(policy=invalid)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "failed"
        assert not run["search_attempts"]
        assert scenario.requests == []


async def test_tool_rounds_and_total_queries_are_bounded(mock_scout):
    def primary(name, data, messages):
        if name == "SearchPlanDraft":
            return normal_policy(name, data, messages) | {"title_variants": ["Data Analyst", "BI Analyst"]}
        return normal_policy(name, data, messages)

    scenario = mock_scout(
        policy=primary, scout_tool_rounds=1, scout_max_queries=2,
        transport=lambda request: httpx.Response(200, json={"count": 0, "results": []}),
    )
    async with scenario.client() as client:
        run = await start(client)
        assert [item["broadening_round"] for item in run["search_attempts"]] == [0, 1]
        assert len(scenario.requests) == 2
        assert len([item for item in run["model_attempts"] if item["operation"] == "select_tool"]) == 2
