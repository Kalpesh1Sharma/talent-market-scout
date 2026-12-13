"""Local model and job-search adapters for the curated fictional scenarios."""

from collections.abc import Sequence
from datetime import datetime, timedelta
import json
import re

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

from talent_market_scout.domain import EvidenceOrigin, Insight
from talent_market_scout.jobs.base import SearchQuery, SearchResult, SearchStopReason
from talent_market_scout.reporting import fallback_selection
from talent_market_scout.synthetic import PROVIDER, bangalore, texas

BANGALORE_SCOPE = {"country": "in", "locality": "Bangalore"}
TEXAS_SCOPE = {"country": "us", "locality": "Texas"}
_SKILL_PHRASE = re.compile(r"(?:^|\n)(([^\n]+?) is (required|preferred) for this assignment\.)")


class SandboxChat(BaseChatModel):
    """Emit the same tool-call shapes as the model adapters, entirely locally."""

    @property
    def _llm_type(self) -> str:
        return "scout-sandbox"

    def bind_tools(self, tools: Sequence, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(tool) for tool in tools], **kwargs)

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        tool = kwargs["tools"][0]["function"]["name"]
        content = messages[-1].content
        assert isinstance(content, str)
        inputs = json.loads(content)

        if tool == "RequestAssessment":
            args = self._assess(inputs)
        elif tool == "SearchPlanDraft":
            args = {"title_variants": [inputs["request"]["role"]]}
        elif tool == "search_jobs":
            args = inputs["authorized_queries"][0]
        elif tool == "SkillBatchDraft":
            args = {"postings": [
                {"posting_id": row["posting_id"], "skills": [
                    {"skill": skill, "evidence": quote, "requirement": requirement}
                    for quote, skill, requirement in _SKILL_PHRASE.findall(row["description"])
                ]} for row in inputs["postings"]
            ]}
        elif tool == "ReportDraft":
            metrics = {item["metric_id"]: Insight.model_validate(item) for item in inputs["metrics"]}
            args = fallback_selection(metrics, inputs["recommendations"]).model_dump(mode="json")
        else:
            raise ValueError("Unsupported local sandbox tool.")
        message = AIMessage(content="", tool_calls=[{"name": tool, "args": args, "id": f"sandbox-{tool}"}])
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        return self._generate(messages, stop=stop, **kwargs)

    @staticmethod
    def _assess(inputs: dict) -> dict:
        role = inputs["request"]["role"]
        if role == "Data Analyst":
            return {"status": "clear", "reason": "The role and city are specific.", "role": role, "location": BANGALORE_SCOPE}
        if role != "Engineer":
            raise ValueError("Unsupported sandbox hiring request.")
        if any(answer["answer"] == "Mechanical Engineer" for item in inputs["history"] for answer in item["answers"]):
            return {"status": "clear", "reason": "The clarification identifies the discipline.",
                    "role": "Mechanical Engineer", "location": TEXAS_SCOPE}
        return {"status": "ambiguous", "reason": "Engineering discipline changes the search. This demo has a mechanical engineering dataset.",
                "questions": [{"question": "Which engineering discipline should Scout research?", "choices": ["Mechanical Engineer"]}]}


class SyntheticJobs:
    supported_countries = frozenset({"in", "us"})

    def __init__(self, reference: datetime):
        self._reference = reference
        self._postings = {
            ("Data Analyst", "in", "Bangalore"): bangalore(reference)[0],
            ("Mechanical Engineer", "us", "Texas"): texas(reference)[0],
        }

    async def search(self, query: SearchQuery, *, run_id: str | None = None, request_limit: int | None = None) -> SearchResult:
        records = self._postings.get((query.keywords, query.location.country, query.location.locality or ""), [])
        cutoff = self._reference.date() - timedelta(days=(query.max_days_old or 30) - 1)
        results = [record for record in records if record.posted_at and record.posted_at.date() >= cutoff]
        # The fictional feed deliberately repeats its first listing so the real deduper handles it.
        if results:
            results.append(results[0])
        return SearchResult(
            provider=PROVIDER, origin=EvidenceOrigin.MOCK, postings=results[:query.limit], reported_count=len(results),
            requests_used=0, requests_remaining=0,
            stop_reason=SearchStopReason.TARGET_REACHED if len(results) >= query.limit else SearchStopReason.SOURCE_EXHAUSTED,
        )
