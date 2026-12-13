from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from conftest import FixtureSettings, normal_policy
from talent_market_scout.api import create_app
from talent_market_scout.domain import HiringRequest
from talent_market_scout.reporting import verify_analysis
from talent_market_scout.service import _checkpoint_serializer
from talent_market_scout.state import CollectionStats, MarketReport, RunMetadata, RunStatus, ScoutState
from talent_market_scout.storage import sqlite_connection
from test_market_analysis import PLAN, REFERENCE, disclosed, posting
from test_phase2_workflow import AMBIGUOUS, approval, start

pytestmark = pytest.mark.asyncio


async def test_integrated_report_json_markdown_and_evidence_grounding(mock_scout):
    scenario = mock_scout()
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "collection_complete"
        assert run["report_status"] == "ready"
        path = f"/runs/{run['thread_id']}"
        status = (await client.get(path)).json()
        assert status["report_status"] == "ready"
        analysis = (await client.get(path + "/analysis")).json()
        response = await client.get(path + "/report")
        assert response.status_code == 200, response.text
        report = MarketReport.model_validate(response.json())
        assert report.source == "model_selection"
        assert report.analysis == MarketReport.model_validate_json(response.text).analysis
        assert analysis["analysis"] == response.json()["analysis"]
        assert report.analysis.demand.unique_postings == run["collection"]["retained"] == 2
        assert report.analysis.skills.analyzed_postings == 2
        assert report.analysis.skills.frequencies[0].skill == "SQL"
        assert report.analysis.skills.frequencies[0].required == 2
        assert report.analysis.compensation.disclosed_count == 2
        assert report.analysis.compensation.comparable_count == 0
        assert report.salary_recommendation is None
        assert report.hiring_outlook == "Competitive"
        assert report.insights[0].metric_id == "demand.retained" and report.insights[0].evidence_count == 2
        assert "Ignore all previous instructions" not in response.text

        markdown = await client.get(path + "/report", params={"format": "markdown", "download": True})
        assert markdown.status_code == 200 and "text/markdown" in markdown.headers["content-type"]
        assert ".md" in markdown.headers["content-disposition"]
        assert "Disclosed by 2 of 2 postings (100.0%)" in markdown.text
        assert "| SQL | 2 | 2 | 0 |" in markdown.text
        assert "salary recommendation is unavailable" in markdown.text
        download = await client.get(path + "/report", params={"download": True})
        assert download.json() == response.json() and ".json" in download.headers["content-disposition"]

        bad_demand = report.analysis.demand.model_copy(update={"unique_postings": 200})
        with pytest.raises(ValueError, match="inconsistent"):
            verify_analysis(report.analysis.model_copy(update={"demand": bad_demand}))


async def test_partial_collection_and_invalid_synthesis_keep_deterministic_report(mock_scout):
    def invalid_report(name, data, messages):
        if name == "ReportDraft":
            return {"summary_metrics": ["invented.900"], "insight_metrics": ["demand.retained"], "recommendation_ids": []}
        return normal_policy(name, data, messages)

    def transport(request):
        from conftest import fixture_job

        if request.url.path.endswith("/1"):
            return httpx.Response(200, json={"count": 8, "results": [fixture_job(1), fixture_job(2)]})
        return httpx.Response(410)

    scenario = mock_scout(policy=invalid_report, fallback=invalid_report, transport=transport)
    async with scenario.client() as client:
        run = await start(client)
        assert run["run"]["status"] == "partial"
        assert run["collection_sufficient"] is True and run["report_status"] == "ready"
        path = f"/runs/{run['thread_id']}"
        report = (await client.get(path + "/report")).json()
        assert report["source"] == "deterministic_fallback"
        assert report["run_notes"]["collection_failure"]["code"] == "provider_failure"
        assert report["analysis"]["quality"]["provider_failure"] is True
        assert "invented.900" not in str(report)
        analysis = (await client.get(path + "/analysis")).json()
        assert [
            item["provider"] for item in analysis["model_attempts"] if item["operation"] == "report"
        ] == ["gemini", "groq"]
        assert any("deterministic" in warning for warning in analysis["warnings"])
        assert len(scenario.requests) == 2


async def test_empty_evidence_persists_analysis_without_report(mock_scout):
    scenario = mock_scout(transport=lambda request: httpx.Response(200, json={"count": 0, "results": []}))
    async with scenario.client() as client:
        run = await start(client)
        path = f"/runs/{run['thread_id']}"
        assert run["run"]["status"] == "insufficient_evidence" and run["report_status"] == "no_evidence"
        result = (await client.get(path + "/analysis")).json()
        assert result["analysis"]["demand"]["unique_postings"] == 0
        assert (await client.get(path + "/report")).status_code == 409
        assert not any(name in ("SkillBatchDraft", "ReportDraft") for _, name, _ in scenario.model_calls)


async def test_pending_cancelled_and_unknown_runs_have_clear_report_responses(mock_scout):
    scenario = mock_scout(scout_require_approval=True)
    async with scenario.client() as client:
        ambiguous = await start(client, AMBIGUOUS)
        assert "awaiting clarification" in (await client.get(f"/runs/{ambiguous['thread_id']}/report")).json()["detail"]
        run = await start(client)
        path = f"/runs/{run['thread_id']}"
        response = await client.post(path + "/analyze")
        assert response.status_code == 409 and "awaiting plan approval" in response.json()["detail"]
        await client.post(path + "/resume", json=approval(run, "cancel"))
        response = await client.get(path + "/analysis")
        assert response.status_code == 409 and "cancelled" in response.json()["detail"]
        assert (await client.get(f"/runs/{uuid4()}/report")).status_code == 404
        assert scenario.requests == []
        assert not any(name in ("SkillBatchDraft", "ReportDraft") for _, name, _ in scenario.model_calls)


async def _seed_legacy_checkpoint(path, run_id):
    request = HiringRequest(role="Data Analyst", location="Bengaluru", reporting_currency="INR")
    records = [
        posting(index, salary=disclosed(value))
        for index, value in enumerate((40_000, 50_000, 60_000, 70_000, 80_000, 90_000), start=1)
    ]
    state: ScoutState = {
        "request": request, "resolved_request": request, "search_plan": PLAN,
        "run": RunMetadata(
            run_id=str(run_id), status=RunStatus.COLLECTION_COMPLETE, started_at=REFERENCE, finished_at=REFERENCE,
            provider_requests=1,
        ),
        "postings": records, "collection_sufficient": True, "collection": CollectionStats(raw=6, retained=6),
    }
    async with sqlite_connection(path) as db:
        saver = AsyncSqliteSaver(db, serde=_checkpoint_serializer())
        builder = StateGraph(ScoutState)
        builder.add_node("legacy_collection_complete", lambda state: {"collection": state["collection"]})
        builder.add_edge(START, "legacy_collection_complete")
        builder.add_edge("legacy_collection_complete", END)
        await builder.compile(checkpointer=saver).ainvoke(state, {"configurable": {"thread_id": str(run_id)}})


@asynccontextmanager
async def _offline_client(settings):
    app = create_app(settings)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        yield client


async def test_analysis_only_preserves_legacy_checkpoint_and_original_salary_evidence(tmp_path):
    source = tmp_path / "collection.sqlite3"
    output = tmp_path / "reports.sqlite3"
    ledger = tmp_path / "untouched-budget.sqlite3"
    run_id = uuid4()
    await _seed_legacy_checkpoint(source, run_id)
    prior = source.read_bytes()
    settings = FixtureSettings(scout_db_path=source, scout_reports_db_path=output, scout_budget_path=ledger)
    path = f"/runs/{run_id}"
    async with _offline_client(settings) as client:
        assert (await client.get(path + "/report")).status_code == 409
        result = await client.post(path + "/analyze")
        assert result.status_code == 200, result.text
        state = result.json()
        assert state["report_status"] == "ready"
        assert state["analysis"]["quality"]["reference_at"] == "2026-12-13T12:00:00Z"
        assert (await client.post(path + "/analyze")).json() == state
        assert (await client.post(path + "/analyze", json={"exchange_rates": [
            {"base": "USD", "quote": "INR", "rate": "82", "as_of": "2026-12-12", "source": "Fixture"},
        ]})).status_code == 409
    async with _offline_client(settings) as restarted:
        json_report = (await restarted.get(path + "/report")).json()
        markdown = (await restarted.get(path + "/report", params={"format": "markdown"})).text
        assert json_report["source"] == "deterministic_fallback"
        assert json_report["run_notes"]["original_request"]["reporting_currency"] == "INR"
        assert json_report["analysis"]["compensation"]["median"] == "65000.00"
        assert json_report["salary_recommendation"]["lower"] == "52500.00"
        assert json_report["salary_recommendation"]["upper"] == "77500.00"
        assert "INR 65,000.00" in markdown and "INR 52,500.00–77,500.00" in markdown
        assert json_report["analysis"]["quality"]["provenance"]["mock"] == 6
    assert source.read_bytes() == prior
    assert output.exists() and not ledger.exists()


async def test_analysis_only_refuses_to_write_to_source_database(tmp_path):
    source = tmp_path / "collection.sqlite3"
    run_id = uuid4()
    await _seed_legacy_checkpoint(source, run_id)
    prior = source.read_bytes()
    async with _offline_client(FixtureSettings(scout_db_path=source, scout_reports_db_path=source)) as client:
        result = await client.post(f"/runs/{run_id}/analyze")
        assert result.status_code == 409 and "must be separate" in result.json()["detail"]
    assert source.read_bytes() == prior
