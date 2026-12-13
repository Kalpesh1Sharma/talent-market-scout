import json

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_google_genai import ChatGoogleGenerativeAI

from conftest import normal_policy
from talent_market_scout.graph import SearchPlanDraft
from talent_market_scout.llms import ModelExecutionError, ModelRunner
from test_phase2_workflow import CLEAR, start

pytestmark = pytest.mark.asyncio


async def test_recruiter_prompt_and_authoritative_plan_fields(mock_scout):
    scenario = mock_scout(scout_require_approval=True)
    request = CLEAR | {"preferences": {"required_skills": ["SQL"], "work_arrangement": "hybrid"}}
    async with scenario.client() as client:
        run = await start(client, request)
        planning = next(messages for _, name, messages in scenario.model_calls if name == "SearchPlanDraft")
        prompt = planning[0].content
        for phrase in (
            "recruiter's hiring-market research", "Adzuna", "geographic scope", "explicit user preferences",
            "recency", "market coverage", "target sample size", "API efficiency",
            "job applications", "candidate outreach", "Do not introduce required skills",
            "postings across seniority levels",
        ):
            assert phrase in prompt
        plan = run["original_plan"]
        assert plan["preferences"]["required_skills"] == ["SQL"]
        assert plan["preferences"]["work_arrangement"] == "hybrid"
        assert plan["location"] == {"country": "in", "locality": "Bengaluru"}
        assert plan["date_range"] == {"start": "2026-11-14", "end": "2026-12-13"}
        assert plan["target_posting_count"] == 4
        assert "Adzuna" in plan["rationale"] and "30-day window" in plan["rationale"]
        assert "Postings across seniority levels are in scope." in " ".join(run["assumptions"])
        assert scenario.requests == []


@pytest.mark.parametrize(
    ("raw_text", "diagnostics"),
    [
        ('{"title_variants":["Data Analyst"]', [("structured_parse", "invalid_json", None)]),
        (
            '{"title_variants":[321],"fixture-private-key":"fixture-private-response"}',
            [("schema_validation", "string_type", "title_variants.0"), ("schema_validation", "extra_forbidden", "*")],
        ),
    ],
)
async def test_gemini_native_json_diagnostics_are_bounded_and_redacted(monkeypatch, raw_text, diagnostics):
    async def fake_generate(self, messages, **kwargs):
        assert kwargs["response_mime_type"] == "application/json"
        schema = kwargs["response_json_schema"]
        assert set(schema["properties"]) == {"title_variants"}
        assert "$defs" not in schema
        result = AIMessage(content=[{"type": "text", "text": raw_text}])
        return ChatResult(generations=[ChatGeneration(message=result)])

    monkeypatch.setattr(ChatGoogleGenerativeAI, "_agenerate", fake_generate)
    gemini = ChatGoogleGenerativeAI(model="gemini-3.5-flash-lite", api_key="fixture-key", vertexai=False)
    trace = []
    with pytest.raises(ModelExecutionError):
        await ModelRunner([("gemini", gemini)], timeout=1, retries=0).structured(
            "planning", [HumanMessage("Fixture planning request")], SearchPlanDraft, lambda value: value, trace,
        )
    assert [(issue.category, issue.code, issue.field_path) for issue in trace[0].diagnostics] == diagnostics
    assert "fixture-private" not in trace[0].model_dump_json()


async def test_semantic_scope_diagnostic_falls_back_without_changing_user_fields(mock_scout):
    def unrelated(name, data, messages):
        if name == "SearchPlanDraft":
            return {"title_variants": ["Unrelated fixture vacancy"]}
        return normal_policy(name, data, messages)

    scenario = mock_scout(policy=unrelated, fallback=normal_policy, scout_require_approval=True)
    async with scenario.client() as client:
        run = await start(client)
        planning = [attempt for attempt in run["model_attempts"] if attempt["operation"] == "planning"]
        assert planning[0]["diagnostics"] == [{
            "category": "scope_validation", "code": "unrelated_variant", "field_path": "title_variants.0",
        }]
        assert (planning[1]["provider"], planning[1]["outcome"]) == ("groq", "success")
        assert "Unrelated fixture vacancy" not in json.dumps(run)
        assert run["original_plan"]["title_variants"] == ["Data Analyst"]
        assert scenario.requests == []


async def test_provider_error_diagnostics_keep_status_and_drop_response(mock_scout):
    def provider_failure(name, data, messages):
        if name == "SearchPlanDraft":
            request = httpx.Request("POST", "https://example.invalid/?key=fixture-sensitive")
            response = httpx.Response(503, request=request, text="fixture-sensitive content")
            raise httpx.HTTPStatusError("fixture-sensitive response", request=request, response=response)
        return normal_policy(name, data, messages)

    scenario = mock_scout(policy=provider_failure, fallback=normal_policy, scout_require_approval=True)
    async with scenario.client() as client:
        run = await start(client)
        attempt = next(item for item in run["model_attempts"] if item["operation"] == "planning")
        assert attempt["outcome"] == "provider_error"
        assert attempt["http_status"] == 503
        assert attempt["diagnostics"] == [{"category": "provider", "code": "provider_error", "field_path": None}]
        assert "fixture-sensitive" not in json.dumps(run)
