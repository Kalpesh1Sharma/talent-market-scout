import json
import socket

import httpx
import pytest
from langchain_core.messages import AIMessage

from conftest import normal_policy
from test_phase2_workflow import CLEAR, approval, start

pytestmark = pytest.mark.asyncio
BANGALORE = CLEAR | {"location": "Bangalore, India"}


def _suggest(*variants):
    def policy(name, data, messages):
        if name == "SearchPlanDraft":
            return {"title_variants": list(variants)}
        return normal_policy(name, data, messages)

    return policy


def _planning_attempts(run):
    return [attempt for attempt in run["model_attempts"] if attempt["operation"] == "planning"]


async def test_mixed_variants_keep_primary_and_normalize_duplicates(mock_scout):
    scenario = mock_scout(
        policy=_suggest(" BI    Analyst ", "Fixture Sales Manager", "Senior Data Analyst", "bi analyst", " "),
        fallback=normal_policy,
        scout_require_approval=True,
    )
    request = BANGALORE | {"preferences": {"required_skills": ["SQL"]}}
    async with scenario.client() as client:
        run = await start(client, request)
    plan = run["original_plan"]
    assert plan["title_variants"] == ["Data Analyst", "BI Analyst"]
    assert plan["preferences"]["seniority"] is None
    assert plan["preferences"]["required_skills"] == ["SQL"]
    assert plan["location"] == {"country": "in", "locality": "Bengaluru"}
    assert plan["target_posting_count"] == 4
    assert plan["date_range"] == {"start": "2026-11-14", "end": "2026-12-13"}
    assert run["failure"] is None
    assert run["planning_outcome"] == "partial_variant_acceptance"
    attempt, = _planning_attempts(run)
    assert (attempt["provider"], attempt["outcome"]) == ("gemini", "partial_acceptance")
    assert [(item["field_path"], item["code"]) for item in attempt["diagnostics"]] == [
        ("title_variants.1", "unrelated_variant"),
        ("title_variants.2", "changed_seniority"),
        ("title_variants.4", "blank_variant"),
    ]
    assert "Fixture Sales Manager" not in json.dumps(run)
    assert run["retries"]["model"] == 0 and scenario.requests == []


async def test_explicit_seniority_conflicts_are_filtered_individually(mock_scout):
    scenario = mock_scout(
        policy=_suggest("Junior Data Analyst", "Senior Junior Data Analyst", "Senior BI Analyst", "BI Analyst"),
        scout_require_approval=True,
    )
    async with scenario.client() as client:
        run = await start(client, BANGALORE | {"preferences": {"seniority": "Senior"}})
    plan = run["original_plan"]
    assert plan["title_variants"] == ["Data Analyst", "Senior BI Analyst", "BI Analyst"]
    assert plan["preferences"]["seniority"] == "Senior"
    assert [item["code"] for item in _planning_attempts(run)[0]["diagnostics"]] == [
        "changed_seniority", "changed_seniority",
    ]


async def test_suggested_titles_cannot_exceed_configured_query_limit(mock_scout):
    scenario = mock_scout(
        policy=_suggest("BI Analyst", "Data Analyst Reporting", "Data Analyst Insights"),
        scout_require_approval=True, scout_max_queries=2,
    )
    async with scenario.client() as client:
        run = await start(client, BANGALORE)
    assert run["original_plan"]["title_variants"] == ["Data Analyst", "BI Analyst"]
    assert [item["code"] for item in _planning_attempts(run)[0]["diagnostics"]] == [
        "variant_limit", "variant_limit",
    ]


@pytest.mark.parametrize("decision", ["approve", "cancel"])
async def test_both_semantic_failures_fall_back_to_primary_and_respect_approval(mock_scout, decision):
    scenario = mock_scout(
        policy=_suggest("Software Engineer"),
        fallback=_suggest("Senior Data Analyst"),
        scout_require_approval=True,
    )
    async with scenario.client() as client:
        run = await start(client, BANGALORE)
        assert run["run"]["status"] == "awaiting_approval"
        assert run["planning_outcome"] == "deterministic_fallback"
        assert run["failure"] is None
        assert run["original_plan"]["title_variants"] == ["Data Analyst"]
        assert any("Deterministic planning fallback" in warning for warning in run["warnings"])
        assert [(item["provider"], item["outcome"]) for item in _planning_attempts(run)] == [
            ("gemini", "semantic_validation_failed"), ("groq", "semantic_validation_failed"),
        ]
        assert scenario.requests == []
        result = await client.post(f"/runs/{run['thread_id']}/resume", json=approval(run, decision))
        assert result.status_code == 200, result.text
        resumed = result.json()
        assert resumed["planning_outcome"] == "deterministic_fallback"
        if decision == "approve":
            assert resumed["run"]["status"] == "collection_complete"
            assert [request[1] for request in scenario.requests] == ["Data Analyst"]
        else:
            assert resumed["run"]["status"] == "cancelled" and scenario.requests == []


@pytest.mark.parametrize(
    ("problem", "outcome", "failure"),
    [("transport", "timeout", "model_unavailable"), ("malformed", "invalid_response", "invalid_model_response")],
)
async def test_unresolved_assessment_reports_actual_failure_category(mock_scout, problem, outcome, failure):
    def policy(name, data, messages):
        assert name == "RequestAssessment"
        if problem == "transport":
            raise httpx.ReadTimeout("fixture")
        return AIMessage(content="invalid fixture JSON")

    scenario = mock_scout(policy=policy, fallback=policy)
    async with scenario.client() as client:
        run = await start(client, BANGALORE)
    assert run["failure"]["code"] == failure
    assert [item["outcome"] for item in run["model_attempts"]] == [outcome, outcome]
    assert run["planning_outcome"] is None and scenario.requests == []


async def test_assessment_cannot_add_unrequested_seniority_to_primary(mock_scout):
    def policy(name, data, messages):
        if name == "RequestAssessment":
            return normal_policy(name, data, messages) | {"role": "Senior Data Analyst"}
        return normal_policy(name, data, messages)

    scenario = mock_scout(policy=policy, fallback=normal_policy, scout_require_approval=True)
    async with scenario.client() as client:
        run = await start(client, BANGALORE)
    assert run["original_plan"]["title_variants"] == ["Data Analyst"]
    assert run["model_attempts"][0]["diagnostics"][0]["code"] == "ungrounded_seniority"
    assert scenario.requests == []


async def test_mock_workflow_ignores_conflicting_environment_paths_and_dotenv(mock_scout, tmp_path, monkeypatch):
    poisoned_checkpoint = tmp_path / "runtime-checkpoint.sqlite3"
    poisoned_budget = tmp_path / "runtime-budget.sqlite3"
    (tmp_path / ".env").write_text(
        "SCOUT_REQUIRE_APPROVAL=true\nSCOUT_TOOL_ROUNDS=4\nSCOUT_INITIAL_RECENCY_DAYS=21\n",
        encoding="utf-8",
    )
    for name, value in {
        "SCOUT_ENABLE_LIVE": "true", "SCOUT_REQUIRE_APPROVAL": "true",
        "SCOUT_TARGET_POSTINGS": "100", "SCOUT_MIN_POSTINGS": "80", "ADZUNA_RUN_REQUEST_BUDGET": "1",
        "SCOUT_DB_PATH": str(poisoned_checkpoint), "SCOUT_BUDGET_PATH": str(poisoned_budget),
    }.items():
        monkeypatch.setenv(name, value)
    scenario = mock_scout()
    assert scenario.config.scout_enable_live is False
    assert scenario.config.scout_tool_rounds == 2
    assert scenario.config.adzuna_run_request_budget == 6
    async with scenario.client() as client:
        run = await start(client, BANGALORE)
    assert run["run"]["status"] == "collection_complete"
    assert run["original_plan"]["target_posting_count"] == 4
    assert run["search_attempts"][0]["query"]["max_days_old"] == 30
    assert len(scenario.requests) == 1
    assert not poisoned_checkpoint.exists() and not poisoned_budget.exists()


async def test_external_network_is_blocked_in_tests():
    with pytest.raises(pytest.fail.Exception, match="cannot access the external network"):
        socket.getaddrinfo("external.invalid", 443)
