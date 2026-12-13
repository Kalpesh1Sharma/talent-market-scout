from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from talent_market_scout.domain import (
    AnalysisResult,
    ClarificationAnswer,
    ClarificationQuestion,
    ClarificationRound,
    CompensationSummary,
    DateRange,
    EvidenceCounts,
    HiringRequest,
    HiringOutlook,
    Insight,
    MarketBrief,
    PostedSalary,
    SearchLocation,
    SearchPlan,
)
from talent_market_scout.state import RetryCounters, RunMetadata, ScoutState


def test_hiring_request_normalizes_required_fields():
    request = HiringRequest(role="  Data Engineer ", location=" Bengaluru ")
    assert request.role == "Data Engineer"
    assert request.location == "Bengaluru"
    assert request.preferences.required_skills == []

    with pytest.raises(ValidationError):
        HiringRequest(role=" ", location="Bengaluru")


def test_plan_rejects_reversed_dates_and_duplicate_titles():
    with pytest.raises(ValidationError, match="on or before"):
        DateRange(start=date(2026, 12, 12), end=date(2026, 11, 12))

    with pytest.raises(ValidationError, match="distinct"):
        SearchPlan(
            title_variants=["Data engineer", "DATA   ENGINEER"],
            location=SearchLocation(country="IN"),
            date_range=DateRange(start=date(2026, 11, 12), end=date(2026, 12, 12)),
            target_posting_count=50,
        )


def test_clarification_requires_one_to_three_questions_and_valid_answer_ids():
    question = ClarificationQuestion(id="country", question="Which country should we search?")
    with pytest.raises(ValidationError):
        ClarificationRound(questions=[])
    with pytest.raises(ValidationError):
        ClarificationRound(questions=[question] * 4)
    with pytest.raises(ValidationError, match="distinct questions"):
        ClarificationRound(
            questions=[question],
            answers=[ClarificationAnswer(question_id="region", answer="India")],
        )


def test_salary_validation_and_empty_compensation():
    assert PostedSalary(maximum=Decimal("75000")).minimum is None
    with pytest.raises(ValidationError, match="at least one"):
        PostedSalary()
    with pytest.raises(ValidationError, match="must not exceed"):
        PostedSalary(minimum=Decimal("80000"), maximum=Decimal("75000"))
    with pytest.raises(ValidationError, match="quantiles"):
        CompensationSummary(disclosed_count=0, comparable_count=0, median=Decimal("75000"))
    assert CompensationSummary(disclosed_count=0, comparable_count=0).disclosure_rate is None


def test_market_brief_round_trips_json_with_fixture_evidence():
    brief = MarketBrief(
        hiring_request=HiringRequest(role="Data Engineer", location="Bengaluru"),
        search_plan=SearchPlan(
            title_variants=["Data engineer"],
            location=SearchLocation(country="IN", locality="Bengaluru"),
            date_range=DateRange(start=date(2026, 11, 12), end=date(2026, 12, 12)),
            target_posting_count=50,
        ),
        generated_at=datetime(2026, 12, 13, tzinfo=UTC),
        summary="Schema fixture",
        insights=[Insight(statement="Fixture observation", confidence="low", evidence_count=1)],
        analysis=AnalysisResult(evidence=EvidenceCounts(mock=1)),
        hiring_outlook_reason="No market conclusion from this fixture",
    )
    restored = MarketBrief.model_validate_json(brief.model_dump_json())
    assert restored == brief
    assert (restored.analysis.evidence.live, restored.analysis.evidence.mock) == (0, 1)
    assert restored.search_plan.location.country == "in"
    assert restored.hiring_outlook is None
    assert [category.value for category in HiringOutlook] == ["Favourable", "Competitive", "Hard to fill"]


def test_langgraph_accepts_typed_state_and_enforces_retry_schema(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    with pytest.raises(ValidationError):
        RetryCounters(search_broadening=3)

    def resolve(state: ScoutState) -> dict[str, HiringRequest]:
        return {"resolved_request": state["request"]}

    graph = StateGraph(ScoutState)
    graph.add_node("resolve", resolve)
    graph.add_edge(START, "resolve")
    graph.add_edge("resolve", END)
    request = HiringRequest(role="Data Engineer", location="Bengaluru")
    state: ScoutState = {"request": request, "run": RunMetadata(run_id="test", started_at=datetime.now(UTC))}
    assert graph.compile().invoke(state)["resolved_request"] == request
