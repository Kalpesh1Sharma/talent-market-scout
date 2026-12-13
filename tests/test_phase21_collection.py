from datetime import UTC, date, datetime

import httpx
import pytest

from conftest import fixture_job, normal_policy
from talent_market_scout.collection import filter_postings
from talent_market_scout.domain import DateRange, JobPosting, PostingQualityWarning, SearchLocation, SearchPlan
from talent_market_scout.state import DuplicateReason, ExclusionReason
from test_phase2_workflow import start

ROLE_DESCRIPTION = (
    "The analyst builds operational dashboards for fulfillment teams, validates inventory feeds against "
    "warehouse records, and explains week over week variances to regional operations leads. "
    "The role also audits SQL transformations before publishing daily metrics, investigates missing shipments "
    "with logistics partners, and documents repeatable checks for planning managers."
)


def _posting(posting_id: str, **changes) -> JobPosting:
    return JobPosting.model_validate({
        "provider": "fixture", "posting_id": posting_id, "country": "in", "origin": "mock",
        "collected_at": "2026-12-13T08:00:00Z", "posted_at": "2026-12-12T18:00:00Z",
        "title": "Data Analyst", "employer": "Fixture Employer", "location": "Bangalore",
        "url": f"https://example.invalid/jobs/{posting_id}", "description": ROLE_DESCRIPTION,
        **changes,
    })


def _filter(*postings: JobPosting):
    plan = SearchPlan(
        primary_role="Data Analyst", title_variants=["Data Analyst"],
        location=SearchLocation(country="in", locality="Bengaluru"),
        date_range=DateRange(start=date(2026, 12, 1), end=date(2026, 12, 13)),
        target_posting_count=20,
    )
    return filter_postings(list(postings), [], plan)


def test_exact_identity_and_canonical_listing_url_have_separate_removal_reasons():
    first = _posting("one", url="https://example.invalid/jobs/analyst-1?utm_source=feed&id=1")
    same_id = _posting("one", title="New title for the same provider ID")
    same_link = _posting(
        "two", employer="FIXTURE EMPLOYER", location="Bengaluru",
        url="https://example.invalid/jobs/analyst-1?id=1&utm_campaign=other-feed",
    )
    kept, stats = _filter(first, same_id, same_link)
    assert kept == [first]
    assert stats.duplicates == 2
    assert stats.duplicate_reasons == {DuplicateReason.PROVIDER_ID: 1, DuplicateReason.POSTING_URL: 1}


def test_corroborated_syndication_is_removed_across_provider_ids():
    first = _posting("one", description=f"Requisition ID: DA-41029. {ROLE_DESCRIPTION}")
    second = _posting(
        "two", provider="fixture-syndication", posted_at="2026-12-13T06:00:00Z",
        description=f"Job reference: DA-41029. {ROLE_DESCRIPTION.replace('week over week', 'weekly')}",
    )
    kept, stats = _filter(first, second)
    assert kept == [first]
    assert stats.duplicate_reasons == {DuplicateReason.REQUISITION_ID: 1}
    assert stats.suspected_duplicates == 0


def test_near_duplicates_with_distinct_urls_are_flagged_and_retained():
    first = _posting("one")
    second = _posting("two", description=ROLE_DESCRIPTION.replace("missing shipments", "delayed shipments"))
    kept, stats = _filter(first, second)
    assert [posting.posting_id for posting in kept] == ["one", "two"]
    assert all(PostingQualityWarning.POSSIBLE_DUPLICATE in posting.quality_warnings for posting in kept)
    assert first.quality_warnings == []
    assert stats.duplicates == 0 and stats.suspected_duplicates == 2
    assert stats.quality_warnings == {PostingQualityWarning.POSSIBLE_DUPLICATE: 2}


def test_conflicting_requisitions_and_shared_boilerplate_stay_distinct():
    first = _posting("one", description=f"Requisition: DA-41029. {ROLE_DESCRIPTION}")
    second = _posting("two", description=f"Requisition: DA-41842. {ROLE_DESCRIPTION}")
    kept, stats = _filter(first, second)
    assert kept == [first, second]
    assert stats.duplicates == stats.suspected_duplicates == 0

    boilerplate = (
        "We are an equal opportunity employer committed to fairness, accessibility, accommodation, inclusion, "
        "respect, integrity, confidentiality, transparency, privacy, and opportunity for every qualified applicant "
        "regardless of age, citizenship, family status, medical condition, background, disability, or origin."
    )
    common_url = "https://example.invalid/careers/jobs"
    third = _posting("three", url=common_url, description=f"{boilerplate} Maintain revenue reports.")
    fourth = _posting("four", url=common_url, description=f"{boilerplate} Analyse service tickets.")
    kept, stats = _filter(third, fourth)
    assert kept == [third, fourth]
    assert stats.duplicates == stats.suspected_duplicates == 0


def test_timestamp_normalization_preserves_instant_and_source_text():
    source = "2026-12-13T12:00:00+05:30"
    posting = _posting("one", posted_at=source, source_posted_at=source, collected_at="2026-12-13T12:30:00+05:30")
    assert posting.source_posted_at == source
    assert posting.posted_at == datetime(2026, 12, 13, 6, 30, tzinfo=UTC)
    assert posting.collected_at == datetime(2026, 12, 13, 7, 0, tzinfo=UTC)
    assert posting.recency_posted_at == posting.posted_at
    assert posting.quality_warnings == []
    assert _filter(posting)[0] == [posting]


def test_future_timestamp_tolerance_never_supplies_recency_evidence():
    within = _posting(
        "one", posted_at="2026-12-13T14:00:00Z", source_posted_at="2026-12-13T14:00:00Z",
    )
    beyond = _posting("two", posted_at="2026-12-13T14:00:01Z")
    crosses_range = _posting("three", posted_at="2026-12-14T01:00:00Z", collected_at="2026-12-13T22:00:00Z")
    kept, stats = _filter(within, beyond, crosses_range)
    assert kept == [within]
    assert within.posted_at.isoformat() == "2026-12-13T14:00:00+00:00"
    assert within.source_posted_at == "2026-12-13T14:00:00Z"
    assert within.recency_posted_at is beyond.recency_posted_at is crosses_range.recency_posted_at is None
    assert within.quality_warnings == [PostingQualityWarning.FUTURE_POSTED_AT]
    assert beyond.quality_warnings == [PostingQualityWarning.SUSPICIOUS_FUTURE_POSTED_AT]
    assert stats.exclusions == {ExclusionReason.FUTURE_TIMESTAMP: 1, ExclusionReason.RECENCY: 1}
    assert stats.quality_warnings == {
        PostingQualityWarning.FUTURE_POSTED_AT: 2, PostingQualityWarning.SUSPICIOUS_FUTURE_POSTED_AT: 1,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [410, 503])
async def test_material_provider_failure_is_partial_even_at_sufficient_threshold(mock_scout, status):
    def provider_error(request):
        if request.url.path.endswith("/1"):
            return httpx.Response(200, json={"count": 9, "results": [fixture_job(1), fixture_job(2)]})
        return httpx.Response(status, text="fixture upstream response")

    scenario = mock_scout(transport=provider_error, scout_min_postings=2)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "partial"
        assert run["collection_sufficient"] is True
        assert run["collection"]["retained"] == 2
        assert run["search_attempts"][0]["outcome"]["http_status"] == status
        assert run["failure"]["code"] == "provider_failure"
        assert not any("sufficiency threshold" in warning for warning in run["warnings"])
        evidence = (await client.get(f"/runs/{run['thread_id']}/postings")).json()["postings"][0]
        assert evidence["source_posted_at"] == "2026-12-12T12:30:00Z"
        assert evidence["quality_warnings"] == ["description_snippet"]
        assert evidence["salary"]["source"] == "disclosed"
        assert evidence["salary"]["period"] is evidence["salary"]["currency"] is None


@pytest.mark.asyncio
async def test_later_success_preserves_earlier_provider_failure(mock_scout):
    def plan(name, data, messages):
        if name == "SearchPlanDraft":
            return {"title_variants": ["Data Analyst", "BI Analyst"]}
        return normal_policy(name, data, messages)

    def provider(request):
        if request.url.params["what"] == "BI Analyst":
            return httpx.Response(200, json={"count": 1, "results": [fixture_job(2)]})
        if request.url.path.endswith("/1"):
            return httpx.Response(200, json={"count": 9, "results": [fixture_job(1)]})
        return httpx.Response(503)

    scenario = mock_scout(policy=plan, transport=provider, adzuna_page_size=1)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "partial"
        assert run["collection_sufficient"] is True
        assert [attempt["outcome"]["stop_reason"] for attempt in run["search_attempts"]] == [
            "service_error", "source_exhausted",
        ]
        assert run["failure"]["code"] == "provider_failure"
