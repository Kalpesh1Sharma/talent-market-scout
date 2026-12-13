from datetime import timedelta

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq

from conftest import FixtureChat, FixtureSettings
from talent_market_scout.analysis_models import SkillAnalysis, SkillBatchResult, SkillEvidence, SkillFrequency
from talent_market_scout.domain import Confidence
from talent_market_scout.llms import ModelRunner
from talent_market_scout.market_analysis import add_coverage, analyze_compensation, analyze_demand, assess_quality
from talent_market_scout.reporting import evidence_metrics
from talent_market_scout.analysis_models import MarketAnalysis
from talent_market_scout.skills import aggregate_skills, extract_skill_batches, priority_skills
from test_market_analysis import PLAN, REFERENCE, posting


def _match(posting_id):
    return {"posting_id": posting_id, "skills": [{"skill": "SQL", "evidence": "SQL required", "requirement": "required"}]}


@pytest.mark.asyncio
async def test_split_retries_only_missing_postings_and_preserves_successes():
    requests = {}

    def policy(name, data, messages):
        batch = data["batch_id"]
        ids = [item["posting_id"] for item in data["postings"]]
        requests[batch] = ids
        if batch == "skills-0001":
            return {"postings": [_match(key) for key in ids[:2]]}
        if batch == "skills-0002":
            return AIMessage(content="malformed fixture")
        return {"postings": [_match(key) for key in ids]}

    models = ModelRunner([("gemini", FixtureChat(policy=policy))], timeout=2, retries=0)
    records = [posting(index) for index in range(8)]
    batches, trace = await extract_skill_batches(records, FixtureSettings(scout_skill_batch_size=4), models)
    assert set(requests["skills-0001.1"]) == set(requests["skills-0001"][2:])
    assert set(requests["skills-0002.1"]) | set(requests["skills-0002.2"]) == set(requests["skills-0002"])
    result = aggregate_skills(records, batches)
    assert result.eligible_postings == result.analyzed_postings == result.frequencies[0].postings == 8
    assert not result.failed_batches
    assert {item.status for item in result.posting_outcomes} == {"analyzed"}
    assert {attempt.batch_id for attempt in trace} == set(requests)
    # A repeated successful result cannot contribute a second count.
    assert aggregate_skills(records, [*batches, batches[-1]]).frequencies[0].postings == 8


@pytest.mark.asyncio
async def test_truncation_is_classified_and_split_depth_is_bounded():
    def truncate(name, data, messages):
        return AIMessage(content='{"postings": [', response_metadata={"finish_reason": "MAX_TOKENS"})

    models = ModelRunner([("gemini", FixtureChat(policy=truncate)), ("groq", FixtureChat(policy=truncate))], timeout=2, retries=3)
    records = [posting(index) for index in range(4)]
    batches, trace = await extract_skill_batches(records, FixtureSettings(scout_skill_split_depth=1), models)
    assert [batch.batch_id for batch in batches] == ["skills-0001", "skills-0001.1", "skills-0001.2"]
    assert len(trace) == 6 and {item.outcome for item in trace} == {"response_truncated"}
    analysis = aggregate_skills(records, batches)
    assert analysis.failed_batches == ["skills-0001.1", "skills-0001.2"]
    assert {item.failure for item in analysis.posting_outcomes} == {"response_truncated"}


class _ProviderFailure(RuntimeError):
    def __init__(self, status, code):
        super().__init__("fixture error contains private response text")
        self.status_code = status
        self.body = {"error": {"code": code, "message": "private fixture"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code", "outcome"),
    [(401, "invalid_api_key", "authentication_failed"), (429, "insufficient_quota", "quota_exhausted"),
     (400, "invalid_json_schema", "unsupported_schema")],
)
async def test_permanent_backend_failure_is_not_retried_across_batches(status, code, outcome):
    def unavailable(name, data, messages):
        try:
            raise _ProviderFailure(status, code)
        except _ProviderFailure as error:
            raise RuntimeError("private wrapper details") from error

    def success(name, data, messages):
        return {"postings": [_match(item["posting_id"]) for item in data["postings"]]}

    records = [posting(index) for index in range(4)]
    models = ModelRunner(
        [("gemini", FixtureChat(policy=unavailable)), ("groq", FixtureChat(policy=success))], timeout=2, retries=3,
    )
    batches, trace = await extract_skill_batches(
        records, FixtureSettings(scout_skill_batch_size=1, scout_skill_concurrency=1), models,
    )
    attempt, = [item for item in trace if item.provider == "gemini"]
    assert attempt.outcome == outcome and attempt.http_status == status
    assert "private" not in attempt.model_dump_json()
    assert aggregate_skills(records, batches).analyzed_postings == 4


@pytest.mark.asyncio
async def test_adapter_output_limits_are_applied_inside_structured_binding(monkeypatch):
    async def gemini(self, messages, **kwargs):
        assert self.max_output_tokens == 4096
        raise _ProviderFailure(400, "invalid_json_schema")

    async def groq(self, messages, **kwargs):
        assert kwargs["max_completion_tokens"] == 4096
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[{
            "name": "SkillBatchDraft", "id": "fixture-call", "args": {"postings": [_match("p000001")]},
        }]))])

    monkeypatch.setattr(ChatGoogleGenerativeAI, "_agenerate", gemini)
    monkeypatch.setattr(ChatGroq, "_agenerate", groq)
    models = ModelRunner([
        ("gemini", ChatGoogleGenerativeAI(model="gemini-3.5-flash-lite", api_key="fixture", vertexai=False)),
        ("groq", ChatGroq(model="openai/gpt-oss-20b", api_key="fixture")),
    ], timeout=2, retries=0)
    records = [posting(1)]
    batches, trace = await extract_skill_batches(records, FixtureSettings(scout_skill_output_tokens=4096), models)
    assert [(item.provider, item.outcome) for item in trace] == [("gemini", "unsupported_schema"), ("groq", "success")]
    assert aggregate_skills(records, batches).analyzed_postings == 1


def test_skill_priority_uses_requirements_role_and_context_and_excludes_generic_terms():
    def frequency(skill, *, category="technology", required=0, contextual=0):
        return SkillFrequency(skill=skill, category=category, postings=5, required=required, preferred=0,
                              contextual_evidence=contextual)

    analysis = SkillAnalysis(total_postings=10, eligible_postings=10, analyzed_postings=10, frequencies=[
        frequency("Analytics", category="generic", required=5), frequency("Java"),
        frequency("SQL", contextual=4), frequency("Power BI"), frequency("Python", required=3),
    ])
    assert [item.skill for item in priority_skills(analysis, "Data Analyst")] == ["Python", "SQL", "Power BI", "Java"]


def test_legacy_skill_labels_are_normalized_when_successful_results_are_reused():
    records = [posting(1)]
    analysis = aggregate_skills(records, [SkillBatchResult(
        batch_id="old", submitted=1, analyzed_posting_ids=["p000001"], submitted_posting_ids=["p000001"],
        evidence=[
            SkillEvidence(provider="fixture", posting_id="1", skill="Analytics", quote="analytics"),
            SkillEvidence(provider="fixture", posting_id="1", skill="Data Analytics", quote="Data Analytics"),
            SkillEvidence(provider="fixture", posting_id="1", skill="Advanced analytics", quote="Advanced analytics"),
        ],
    )])
    assert {(row.skill, row.postings, row.category) for row in analysis.frequencies} == {
        ("Data analytics", 1, "generic"), ("Advanced analytics", 1, "generic"),
    }


def test_partial_bangalore_coverage_lowers_confidence_and_keeps_distinct_denominators():
    records = [posting(index, posted_at=REFERENCE - timedelta(days=1 if index < 4 else 10)) for index in range(19)]
    demand = analyze_demand(records, PLAN, REFERENCE)
    salary = analyze_compensation(records, REFERENCE, None, [])
    skills = SkillAnalysis(total_postings=19, eligible_postings=19, analyzed_postings=9, frequencies=[
        SkillFrequency(skill="SQL", postings=3, required=1, preferred=0),
    ])
    quality = add_coverage(assess_quality(records, REFERENCE, True, False), demand, salary, skills)
    assert quality.skill_confidence is Confidence.LOW
    insights = evidence_metrics(MarketAnalysis(demand=demand, compensation=salary, skills=skills, quality=quality))
    assert (insights["skills.1"].evidence_count, insights["skills.1"].denominator) == (3, 9)
    recent, = [item for key, item in insights.items() if key.startswith("demand.recency_")]
    assert (recent.evidence_count, recent.denominator) == (4, 19)
