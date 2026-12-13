import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage, ToolMessage

from conftest import fixture_job, normal_policy

pytestmark = pytest.mark.asyncio
CLEAR = {"role": "Data Analyst", "location": "Bangalore", "reporting_currency": "INR"}
AMBIGUOUS = {"role": "Engineer", "location": "Texas"}


async def start(client, request=CLEAR):
    response = await client.post("/runs", json=request)
    assert response.status_code == 201, response.text
    return response.json()


def clarification(run, answer=None):
    pending = run["pending"]
    questions = pending["interaction"]["questions"]
    answers = [] if answer is None else [{"question_id": questions[0]["id"], "answer": answer}]
    return {"interaction_id": pending["interaction_id"], "reply": {"type": "clarification", "answers": answers}}


def approval(run, decision="approve", edits=None):
    reply = {"type": "plan_approval", "decision": decision}
    if edits is not None:
        reply["edits"] = edits
    return {"interaction_id": run["pending"]["interaction_id"], "reply": reply}


def trace(label, run):
    pending = run["pending"]
    print("MOCK", label, json.dumps({
        "thread_id": run["thread_id"], "status": run["run"]["status"],
        "interrupt": pending["interaction"]["type"] if pending else None,
        "questions": [item["id"] for item in pending["interaction"].get("questions", [])] if pending else [],
        "requests": run["run"]["provider_requests"], "raw": run["collection"]["raw"],
        "retained": run["collection"]["retained"], "broadening": run["retries"]["search_broadening"],
        "tools": [(attempt["query"]["keywords"], attempt["query"]["max_days_old"], attempt["outcome"]["stop_reason"])
                  for attempt in run["search_attempts"]],
    }))


async def test_demo_clear_request(mock_scout):
    scenario = mock_scout()
    async with scenario.client() as client:
        run = await start(client)
        trace("clear Bangalore", run)
        assert run["run"]["status"] == "collection_complete"
        assert run["pending"] is None
        assert run["resolved_request"]["reporting_currency"] == "INR"
        assert run["original_plan"]["location"] == {"country": "in", "locality": "Bengaluru"}
        assert run["model_attempts"][-1]["operation"] == "select_tool"
        assert scenario.requests == [("/v1/api/jobs/in/search/1", "Data Analyst", "30")]
        assert run["collection"]["retained"] == 2
        assert run["retries"]["search_broadening"] == 0
        assert run == (await client.get(f"/runs/{run['thread_id']}")).json()
        postings = (await client.get(f"/runs/{run['thread_id']}/postings")).json()["postings"]
        assert len(postings) == 2
        assert postings[0]["origin"] == "mock"
        assert "requiring SQL" in postings[0]["description"]
        assert postings[0]["salary"]["currency"] is None
        assert postings[0]["url"] == "https://example.invalid/jobs/1"
        assert "fixture-app-key" not in json.dumps(run)


async def test_demo_ambiguity_recreation_and_run_isolation(mock_scout):
    scenario = mock_scout()
    async with scenario.client() as client:
        run = await start(client, AMBIGUOUS)
        second = await start(client, AMBIGUOUS)
        trace("Texas initial pause", run)
        assert run["run"]["status"] == "awaiting_clarification"
        assert len(run["pending"]["interaction"]["questions"]) == 1
        assert run["pending"]["interaction"]["questions"][0]["choices"]
        assert run["thread_id"] != second["thread_id"]
        assert scenario.requests == []
    async with scenario.client() as client:
        path = f"/runs/{run['thread_id']}"
        pending_response = await client.get(f"{path}/pending")
        assert pending_response.json() == run["pending"]
        valid = clarification(run, "Mechanical Engineer")
        invalid = clarification(run, "Mechanical Engineer")
        invalid["reply"]["answers"][0]["question_id"] = "invalid"
        assert (await client.post(f"{path}/resume", json=invalid)).status_code == 422
        response = await client.post(f"{path}/resume", json=valid)
        assert response.status_code == 200, response.text
        resumed = response.json()
        trace("Texas resumed after app recreation", resumed)
        assert resumed["thread_id"] == run["thread_id"]
        assert resumed["run"]["status"] == "collection_complete"
        assert resumed["request"] == run["request"]
        assert resumed["resolved_request"]["role"] == "Mechanical Engineer"
        assert resumed["clarification_history"][0]["answers"][0]["answer"] == "Mechanical Engineer"
        assert scenario.requests == [("/v1/api/jobs/us/search/1", "Mechanical Engineer", "30")]
        assert (await client.get(f"/runs/{second['thread_id']}")).json() == second
        assert (await client.post(f"{path}/resume", json=valid)).status_code == 409
    async with scenario.client() as client:
        assert (await client.get(f"{path}/postings")).json()["collection"]["retained"] == 2
        assert (await scenario.ledger.status(run["thread_id"])).run_attempted == 1


async def test_empty_vague_and_stale_clarifications_stop_after_two_rounds(mock_scout):
    scenario = mock_scout()
    async with scenario.client() as client:
        run = await start(client, AMBIGUOUS)
        path = f"/runs/{run['thread_id']}/resume"
        blank = clarification(run, "   ")
        assert (await client.post(path, json=blank)).status_code == 422
        first = clarification(run)
        again = (await client.post(path, json=first)).json()
        assert again["run"]["status"] == "awaiting_clarification"
        assert again["pending"]["interaction"]["questions"][0]["id"] == "q2-1"
        assert (await client.post(path, json=first)).status_code == 409
        vague = await client.post(path, json=clarification(again, "I don't know"))
        assert vague.json()["run"]["status"] == "insufficient_input"
        assert len(vague.json()["clarification_history"]) == 2
        assert scenario.requests == []


async def test_role_only_request_can_ask_for_role_and_location(mock_scout):
    def assess_role_only(name, data, messages):
        assert name == "RequestAssessment"
        assert data["request"]["location"] is None
        return {
            "status": "ambiguous", "reason": "Role specialization and market are missing.",
            "questions": [
                {"question": "What type of analyst?", "choices": ["Data Analyst", "Financial Analyst"]},
                {"question": "Which market should we search?"},
            ],
        }

    scenario = mock_scout(policy=assess_role_only)
    async with scenario.client() as client:
        run = await start(client, {"role": "Analyst"})
        assert run["run"]["status"] == "awaiting_clarification"
        assert [question["id"] for question in run["pending"]["interaction"]["questions"]] == ["q1-1", "q1-2"]
        assert scenario.requests == []


async def test_demo_approval_pauses_and_edited_plan_is_recorded(mock_scout):
    scenario = mock_scout(scout_require_approval=True)
    async with scenario.client() as client:
        run = await start(client)
        trace("plan approval pending", run)
        assert run["run"]["status"] == "awaiting_approval" and scenario.requests == []
        path = f"/runs/{run['thread_id']}/resume"
        for edit in (
            {"location": {"country": "in", "locality": "India"}},
            {"title_variants": ["Sales Manager"]},
            {"target_posting_count": 5},
            {"date_range": {"start": "2026-12-12", "end": "2026-01-01"}},
        ):
            assert (await client.post(path, json=approval(run, "edit", edit))).status_code == 422
        assert scenario.requests == []
        wrong_type = {"interaction_id": run["pending"]["interaction_id"], "reply": {"type": "clarification"}}
        assert (await client.post(path, json=wrong_type)).status_code == 422
        resumed = await client.post(path, json=approval(run, "edit", {"target_posting_count": 2}))
        assert resumed.status_code == 200, resumed.text
        edited = resumed.json()
        trace("edited plan resumed", edited)
        assert edited["run"]["status"] == "collection_complete"
        assert edited["original_plan"]["target_posting_count"] == 4
        assert edited["approved_plan"]["target_posting_count"] == 2
        assert edited["revisions"][0]["reason"] == "User edited the proposed plan."


@pytest.mark.parametrize("decision,expected", [("approve", "collection_complete"), ("cancel", "cancelled")])
async def test_approve_or_cancel(mock_scout, decision, expected):
    scenario = mock_scout(scout_require_approval=True)
    async with scenario.client() as client:
        run = await start(client)
        response = await client.post(f"/runs/{run['thread_id']}/resume", json=approval(run, decision))
        assert response.json()["run"]["status"] == expected
        assert len(scenario.requests) == (1 if decision == "approve" else 0)
        if decision == "approve":
            assert response.json()["approved_plan"] == run["original_plan"]
            assert (await scenario.ledger.status(run["thread_id"])).run_attempted == 1


@pytest.mark.parametrize("repeated", [True, False])
async def test_demo_broadening_is_bounded(mock_scout, repeated):
    def sparse(request):
        rows = [fixture_job(1)] if repeated else []
        return httpx.Response(200, json={"count": len(rows), "results": rows})

    scenario = mock_scout(transport=sparse)
    async with scenario.client() as client:
        run = await start(client)
        trace("bounded broadening", run)
        assert run["retries"]["search_broadening"] == 2
        assert run["run"]["status"] == ("partial" if repeated else "insufficient_evidence")
        assert [entry[2] for entry in scenario.requests] == ["30", "60", "90"]
        assert run["collection"]["duplicates"] == (2 if repeated else 0)
        assert run["collection"]["retained"] == int(repeated)
        assert all(revision["plan"]["location"]["locality"] == "Bengaluru" for revision in run["revisions"])


async def test_demo_provider_failure_retains_partial_results(mock_scout):
    def provider_error(request):
        if request.url.path.endswith("/1"):
            return httpx.Response(200, json={"count": 8, "results": [fixture_job(1), fixture_job(2)]})
        return httpx.Response(410, text="fixture sensitive upstream error")

    scenario = mock_scout(transport=provider_error, scout_min_postings=3)
    async with scenario.client() as client:
        run = await start(client)
        trace("permanent provider error with usable results", run)
        assert run["run"]["status"] == "partial"
        assert run["retries"]["search_broadening"] == 0
        assert run["collection"]["retained"] == 2
        outcome = run["search_attempts"][0]["outcome"]
        assert (outcome["stop_reason"], outcome["http_status"], outcome["requests_used"]) == ("auth_error", 410, 2)
        assert "fixture sensitive" not in json.dumps(run)
        assert (await scenario.ledger.status(run["thread_id"])).run_attempted == 2


async def test_scope_filter_dedup_and_tool_results_contain_no_descriptions(mock_scout):
    def multiple(name, data, messages):
        if name == "SearchPlanDraft":
            return normal_policy(name, data, messages) | {"title_variants": ["Data Analyst", "BI Analyst"]}
        return normal_policy(name, data, messages)

    def listings(request):
        if request.url.params["what"] == "Data Analyst":
            rows = [fixture_job(1), fixture_job(2, title="Sales Manager")]
        else:
            rows = [fixture_job(1), fixture_job(3, locality="Mumbai"), fixture_job(4)]
        page = int(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"count": len(rows), "results": rows[(page - 1) * 2 :page * 2]})

    scenario = mock_scout(policy=multiple, transport=listings)
    async with scenario.client() as client:
        run = await start(client)
        assert run["collection"] == {
            "raw": 5, "invalid_upstream": 0, "duplicates": 1, "irrelevant": 2, "retained": 2,
            "exclusions": {"role": 1, "geography": 1},
            "duplicate_reasons": {"provider_id": 1}, "suspected_duplicates": 0,
            "quality_warnings": {"description_snippet": 4},
        }
        assert run["retries"]["search_broadening"] == 0
        tool_messages = [
            msg for _, _, history in scenario.model_calls for msg in history if isinstance(msg, ToolMessage)
        ]
        assert len(tool_messages) == 1
        assert json.loads(tool_messages[0].content)["collected"] == 2
        assert "requiring SQL" not in tool_messages[0].content
        assert tool_messages[0].artifact is None


async def test_approved_dates_and_explicit_preferences_survive_collection(mock_scout):
    def listings(request):
        rows = [
            fixture_job(1, title="Remote Senior Data Analyst", contract_time="full_time"),
            fixture_job(2, title="Remote Data Analyst", contract_time="full_time"),
            fixture_job(3, title="Remote Senior Data Analyst", contract_time="part_time"),
            fixture_job(4, title="Remote Senior Data Analyst", contract_time="full_time", description="Fixture without the skill."),
            fixture_job(5, title="Remote Senior Data Analyst", contract_time="full_time", created="2026-11-01T09:00:00Z"),
        ]
        page = int(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"count": len(rows), "results": rows[(page - 1) * 2 :page * 2]})

    scenario = mock_scout(transport=listings, scout_require_approval=True, scout_target_postings=5)
    request = CLEAR | {
        "role": "Senior Data Analyst",
        "preferences": {"employment_type": "full-time", "work_arrangement": "remote", "required_skills": ["SQL"]},
    }
    async with scenario.client() as client:
        run = await start(client, request)
        path = f"/runs/{run['thread_id']}/resume"
        result = (await client.post(path, json=approval(run))).json()
        assert result["run"]["status"] == "partial"
        assert result["retries"]["search_broadening"] == 0
        assert result["collection"]["retained"] == 1
        assert result["collection"]["exclusions"] == {
            "seniority": 1, "employment": 1, "required_skills": 1, "recency": 1,
        }


async def test_concurrent_resume_claim_across_applications(mock_scout):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def wait_on_provider(request):
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"count": 2, "results": [fixture_job(1), fixture_job(2)]})

    scenario = mock_scout(transport=wait_on_provider, scout_require_approval=True)
    async with scenario.client() as first, scenario.client() as second:
        run = await start(first)
        path = f"/runs/{run['thread_id']}/resume"
        resume = approval(run)
        active = asyncio.create_task(first.post(path, json=resume))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            conflict = await second.post(path, json=resume)
            assert conflict.status_code == 409
        finally:
            release.set()
            completed = await active
        assert completed.json()["run"]["status"] == "collection_complete"
        assert len(scenario.requests) == 1


async def test_unknown_run_and_openapi(mock_scout):
    scenario = mock_scout()
    async with scenario.client() as client:
        prefix = f"/runs/{uuid4()}"
        for suffix in ("", "/pending", "/postings"):
            assert (await client.get(prefix + suffix)).status_code == 404
        spec = (await client.get("/openapi.json")).json()
        assert "/runs/{run_id}/resume" in spec["paths"]
        assert (await client.get("/health")).json() == {"status": "ok"}


async def test_malformed_and_unsupported_models_do_not_run_provider(mock_scout):
    def malformed(name, data, messages):
        return AIMessage(content=[{"type": "text", "text": "non-JSON fixture"}])

    def wrong_country(name, data, messages):
        return normal_policy(name, data, messages) | {"location": {"country": "jp", "locality": "Bengaluru"}}

    scenario = mock_scout(policy=malformed, fallback=wrong_country)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "failed"
        assert run["failure"]["code"] == "semantic_validation_failed"
        assert [attempt["outcome"] for attempt in run["model_attempts"]] == [
            "invalid_response", "semantic_validation_failed",
        ]
        assert scenario.requests == []


async def test_model_cannot_widen_explicit_locality_to_country(mock_scout):
    def wide(name, data, messages):
        if name == "RequestAssessment":
            return {
                "status": "clear", "reason": "Fixture incorrectly widened the market.",
                "role": "Mechanical Engineer", "location": {"country": "us", "locality": None},
            }
        return normal_policy(name, data, messages)

    scenario = mock_scout(policy=wide)
    async with scenario.client() as client:
        run = await start(client, {"role": "Mechanical Engineer", "location": "Texas, US"})
        assert run["run"]["status"] == "failed"
        assert run["model_attempts"][0]["outcome"] == "semantic_validation_failed"
        assert scenario.requests == []
