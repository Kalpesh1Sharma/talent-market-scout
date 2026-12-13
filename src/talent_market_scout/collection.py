import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import date

from langchain_core.messages import AIMessage, ToolCall
from langchain_core.tools import BaseTool, tool

from talent_market_scout.domain import JobPosting, PostingQualityWarning, SearchLocation, SearchPlan
from talent_market_scout.jobs.base import JobsProvider, SearchQuery, SearchStopReason
from talent_market_scout.llms import message_text
from talent_market_scout.posting_identity import DuplicateIndex, posting_key
from talent_market_scout.scope import contains_phrase, covers_place, normalize, role_words, seniority
from talent_market_scout.state import CollectionStats, DuplicateReason, ExclusionReason, SearchAttempt

PERMANENT_STOPS = {
    SearchStopReason.AUTH_ERROR, SearchStopReason.REQUEST_REJECTED, SearchStopReason.RATE_LIMITED,
    SearchStopReason.INVALID_RESPONSE, SearchStopReason.ALREADY_ATTEMPTED,
}
TRANSIENT_STOPS = {SearchStopReason.TIMEOUT, SearchStopReason.NETWORK_ERROR, SearchStopReason.SERVICE_ERROR}
_EMPLOYMENT = {"fulltime": "full time", "parttime": "part time", "temporary": "contract"}


def query_key(query: SearchQuery) -> tuple[str, str, str, int | None]:
    return (
        normalize(query.keywords), query.location.country, normalize(query.location.locality or ""),
        query.max_days_old,
    )


def new_queries(plan: SearchPlan, attempts: list[SearchAttempt], today: date) -> list[SearchQuery]:
    seen = {query_key(attempt.query) for attempt in attempts}
    queries = []
    for title in plan.title_variants:
        query = SearchQuery(
            keywords=title, location=plan.location,
            max_days_old=max(1, (today - plan.date_range.start).days + 1),
            limit=plan.target_posting_count,
        )
        if query_key(query) not in seen:
            queries.append(query)
            seen.add(query_key(query))
    return queries


def create_jobs_tool(provider: JobsProvider, run_id: str, remaining: Callable[[], int]) -> BaseTool:
    @tool(args_schema=SearchQuery, response_format="content_and_artifact")
    async def search_jobs(
        keywords: str, location: SearchLocation, limit: int, max_days_old: int | None = None
    ) -> tuple[str, object]:
        """Search job postings using one of the authorized query objects."""
        query = SearchQuery(keywords=keywords, location=location, limit=limit, max_days_old=max_days_old)
        result = await provider.search(query, run_id=run_id, request_limit=remaining())
        # Only counts and codes go back to the model. Full records stay in the artifact.
        compact = result.outcome().model_dump(mode="json") | {"collected": len(result.postings)}
        return json.dumps(compact), result

    return search_jobs


def select_query(
    value: object, options: list[SearchQuery], *, allow_stop: bool
) -> tuple[AIMessage, ToolCall, SearchQuery] | None:
    if not isinstance(value, AIMessage) or value.invalid_tool_calls:
        raise ValueError("Invalid tool response")
    if not value.tool_calls and allow_stop and message_text(value).strip().casefold() in {"stop", "stop."}:
        return None
    if len(value.tool_calls) != 1:
        raise ValueError("Exactly one search call is required")
    call = value.tool_calls[0]
    if call["name"] != "search_jobs" or not call.get("id"):
        raise ValueError("Invalid search tool name or call ID")
    query = SearchQuery.model_validate(call["args"])
    if query not in options:
        raise ValueError("The query is outside the current authorization or already executed")
    return value, call, query


def _employment(value: str) -> str:
    normalized = normalize(value)
    return _EMPLOYMENT.get(normalized, normalized)


def _has_skill(text: str, skill: str) -> bool:
    pattern = r"\s+".join(re.escape(part) for part in skill.casefold().split())
    return re.search(rf"(?<![\w+#]){pattern}(?![\w+#])", text.casefold()) is not None


def _exclusion(posting: JobPosting, plan: SearchPlan) -> ExclusionReason | None:
    if not any(role_words(title) <= role_words(posting.title) for title in [plan.primary_role or "", *plan.title_variants] if title):
        return ExclusionReason.ROLE
    if posting.country != plan.location.country:
        return ExclusionReason.GEOGRAPHY
    if plan.location.locality and not covers_place(
        " ".join([posting.location or "", *posting.location_hierarchy]), plan.location.locality
    ):
        return ExclusionReason.GEOGRAPHY
    timestamp_warning = posting.timestamp_warning
    if timestamp_warning is PostingQualityWarning.SUSPICIOUS_FUTURE_POSTED_AT:
        return ExclusionReason.FUTURE_TIMESTAMP
    if posting.posted_at is None or not (
        plan.date_range.start <= posting.posted_at.date() <= plan.date_range.end
    ):
        return ExclusionReason.RECENCY
    if timestamp_warning is not None and not (
        plan.date_range.start <= posting.collected_at.date() <= plan.date_range.end
    ):
        return ExclusionReason.RECENCY

    prefs = plan.preferences
    requested_level = prefs.seniority or seniority(plan.primary_role or "")
    if requested_level:
        level = seniority(requested_level)
        if level is not None and seniority(posting.title) != level:
            return ExclusionReason.SENIORITY
        if level is None and not contains_phrase(normalize(posting.title), normalize(requested_level)):
            return ExclusionReason.SENIORITY
    if prefs.employment_type and _employment(prefs.employment_type) not in {
        _employment(posting.employment_type or ""), _employment(posting.working_hours or ""),
    }:
        return ExclusionReason.EMPLOYMENT
    if prefs.work_arrangement and posting.work_arrangement != prefs.work_arrangement:
        if posting.work_arrangement or not contains_phrase(normalize(posting.title), normalize(prefs.work_arrangement)):
            return ExclusionReason.WORK_ARRANGEMENT
    text = f"{posting.title} {posting.description or ''}"
    if any(not _has_skill(text, skill) for skill in prefs.required_skills):
        return ExclusionReason.SKILLS
    return None


def filter_postings(
    raw: list[JobPosting], attempts: list[SearchAttempt], plan: SearchPlan,
) -> tuple[list[JobPosting], CollectionStats]:
    retained = []
    identities = DuplicateIndex()
    exclusions: Counter[ExclusionReason] = Counter()
    duplicate_reasons: Counter[DuplicateReason] = Counter()
    quality: Counter[PostingQualityWarning] = Counter()
    for posting in raw:
        duplicate = identities.classify(posting)
        if duplicate is not None:
            duplicate_reasons[duplicate] += 1
            continue
        quality.update(set(posting.quality_warnings))
        reason = _exclusion(posting, plan)
        if reason is not None:
            exclusions[reason] += 1
        else:
            retained.append(posting)
    retained_keys = {posting_key(posting) for posting in retained}
    flagged = {
        key for pair in identities.possible_pairs if all(key in retained_keys for key in pair) for key in pair
    }
    marker = PostingQualityWarning.POSSIBLE_DUPLICATE
    if flagged:
        retained = [
            posting.model_copy(update={"quality_warnings": list(dict.fromkeys([*posting.quality_warnings, marker]))})
            if posting_key(posting) in flagged else posting
            for posting in retained
        ]
        quality[marker] = len(flagged)
    return retained, CollectionStats(
        raw=len(raw), invalid_upstream=sum(attempt.outcome.invalid_postings for attempt in attempts),
        duplicates=sum(duplicate_reasons.values()), irrelevant=sum(exclusions.values()), retained=len(retained),
        exclusions=dict(exclusions), duplicate_reasons=dict(duplicate_reasons),
        suspected_duplicates=len(flagged), quality_warnings=dict(quality),
    )
