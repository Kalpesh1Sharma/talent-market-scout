import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage

from conftest import FixtureChat, FixtureSettings, normal_policy
from talent_market_scout.analysis_graph import MarketWorkflow
from talent_market_scout.api import create_app
from talent_market_scout.domain import PostedSalary
from talent_market_scout.llms import ModelRunner
from talent_market_scout.market_analysis import analyze_compensation, assess_quality
from talent_market_scout.service import ReportService
from talent_market_scout.state import ReportStatus
from talent_market_scout.storage import RunBusyError, RunClaims
from test_market_analysis import REFERENCE, posting
from test_market_reports import _seed_legacy_checkpoint
from test_phase2_workflow import start

pytestmark = pytest.mark.asyncio
_DESCRIPTION = (
    "The analyst builds operational dashboards for fulfilment teams, validates inventory feeds against warehouse records, "
    "and explains weekly variances to regional operations leads. The role also audits SQL transformations before publishing "
    "daily metrics, investigates missing shipments with logistics partners, and documents repeatable checks for planning managers."
)


async def test_historical_quality_is_recomputed_without_changing_collection_flags():
    raw = [
        posting(1, employer="Example employer", description=_DESCRIPTION),
        posting(2, employer="Example employer", description=_DESCRIPTION + " Supports recurring reviews."),
    ]
    original = [item.model_dump() for item in raw]
    quality = assess_quality(raw, REFERENCE, True, False, historical_duplicates=0)
    assert quality.historical_possible_duplicates == 0
    assert quality.possible_duplicates == 2 and quality.analysis_duplicate_pairs == 1
    assert [item.model_dump() for item in raw] == original


async def test_salary_bias_includes_unusable_disclosed_observations():
    evidence = [
        posting(index, title="Senior Data Analyst", salary=PostedSalary(minimum=70_000, source="disclosed"))
        for index in range(5)
    ]
    result = analyze_compensation(evidence, REFERENCE, None, [])
    assert result.seniority_bias_possible and result.comparable_count == 0
    assert [(item.label, item.count) for item in result.disclosed_seniority] == [("senior", 5)]
    assert not result.comparable_seniority


@asynccontextmanager
async def _reports_client(settings, models, clock=lambda: REFERENCE):
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        app.state.reports = ReportService(settings, models, clock)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client


async def test_regeneration_retries_only_failed_skills_and_publishes_version_atomically(tmp_path, monkeypatch):
    source = tmp_path / "collection.sqlite3"
    output = tmp_path / "reports.sqlite3"
    ledger = tmp_path / "ledger.sqlite3"
    run_id = uuid4()
    await _seed_legacy_checkpoint(source, run_id)
    original = source.read_bytes()
    settings = FixtureSettings(
        scout_db_path=source, scout_reports_db_path=output, scout_budget_path=ledger, scout_skill_batch_size=4,
    )
    submitted = []
    mode = {"regen": False}
    reviewing = asyncio.Event()
    release = asyncio.Event()

    def policy(name, data, messages):
        if name == "SkillBatchDraft":
            ids = [row["posting_id"] for row in data["postings"]]
            submitted.extend(ids)
            if not mode["regen"] and data["batch_id"] == "skills-0002":
                return {"postings": [{"posting_id": "unauthorized", "skills": []}]}
        return normal_policy(name, data, messages)

    class GatedRunner(ModelRunner):
        async def structured(self, operation, messages, *args, **kwargs):
            if operation == "report" and mode["regen"]:
                reviewing.set()
                await release.wait()
            return await super().structured(operation, messages, *args, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("Saved-run analysis must not construct an Adzuna provider")

    monkeypatch.setattr("talent_market_scout.api.AdzunaProvider", forbidden)
    runner = GatedRunner([("gemini", FixtureChat(policy=policy))], timeout=2, retries=0)
    path = f"/runs/{run_id}"
    async with _reports_client(settings, runner, lambda: REFERENCE + timedelta(days=int(mode["regen"]))) as client:
        baseline = await client.post(path + "/analyze")
        assert baseline.status_code == 200, baseline.text
        assert baseline.json()["analysis"]["skills"]["analyzed_postings"] == 4
        version_1 = (await client.get(path + "/report")).json()
        assert version_1["version"] == 1 and "4 of 6" in " ".join(version_1["executive_summary"])
        submitted.clear()
        mode["regen"] = True
        request = asyncio.create_task(client.post(path + "/report/regenerate", json={"retry_failed_skills": True}))
        try:
            await asyncio.wait_for(reviewing.wait(), timeout=5)
            assert (await client.get(path + "/report")).json() == version_1
            competing = await client.post(path + "/report/regenerate")
            assert competing.status_code == 409
        finally:
            release.set()
        result = await request
        assert result.status_code == 200, result.text
        assert result.json()["report_version"] == 2
        assert submitted == ["p000005", "p000006"]
        latest = (await client.get(path + "/report")).json()
        assert latest["version"] == 2 and latest["analysis"]["skills"]["analyzed_postings"] == 6
        assert latest["generated_at"] != version_1["generated_at"]
        assert (await client.get(path + "/report", params={"version": 1})).json() == version_1
    assert source.read_bytes() == original and not ledger.exists()


async def test_failed_regeneration_preserves_previous_report(tmp_path, monkeypatch):
    source = tmp_path / "collection.sqlite3"
    run_id = uuid4()
    await _seed_legacy_checkpoint(source, run_id)
    settings = FixtureSettings(scout_db_path=source, scout_reports_db_path=tmp_path / "reports.sqlite3")
    runner = ModelRunner([("gemini", FixtureChat(policy=normal_policy))], timeout=2, retries=0)
    path = f"/runs/{run_id}"
    async with _reports_client(settings, runner) as client:
        assert (await client.post(path + "/analyze")).status_code == 200
        previous = (await client.get(path + "/report")).json()
        monkeypatch.setattr(MarketWorkflow, "validate", lambda self, state: {"report_status": ReportStatus.FAILED})
        failed = await client.post(path + "/report/regenerate")
        assert failed.status_code == 409
        assert (await client.get(path + "/report")).json() == previous
        assert (await client.get(path + "/report", params={"version": 2})).status_code == 404


async def test_report_recommends_observed_title_and_describes_executed_query(mock_scout):
    from conftest import fixture_job

    def transport(request):
        rows = [fixture_job(index, title="Data Analyst Reporting", company={"display_name": "Fixture Employer"}) for index in range(4)]
        page = int(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"count": 4, "results": rows[(page - 1) * 2:page * 2]})

    scenario = mock_scout(transport=transport)
    async with scenario.client() as client:
        run = await start(client)
        report = (await client.get(f"/runs/{run['thread_id']}/report")).json()
        assert report["recommended_title"] == "Data Analyst Reporting"
        assert "4 of 4" in report["recommended_title_reason"]
        assert report["run_notes"]["executed_search_summary"] == (
            "Recorded 1 query in Bengaluru (IN) across 2 provider calls. The collection retained 4 postings."
        )
        assert any(item["metric_id"] == "demand.employer_concentration" for item in report["insights"])
        assert any("Bengaluru" in item for item in report["recommendations"])


async def test_run_claim_is_released_after_an_abrupt_process_exit(tmp_path):
    path = tmp_path / "fixture.sqlite3"
    marker = """
import asyncio
from pathlib import Path
import sys
from talent_market_scout.storage import RunClaims

async def main():
    claims = RunClaims(Path(sys.argv[1]))
    await claims.initialize()
    async with claims.claim("fixture"):
        print("held", flush=True)
        await asyncio.Event().wait()

asyncio.run(main())
"""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", marker, str(path), stdout=asyncio.subprocess.PIPE, creationflags=flags,
    )
    try:
        assert (await asyncio.wait_for(process.stdout.readline(), timeout=5)).strip() == b"held"
        claims = RunClaims(path)
        with pytest.raises(RunBusyError):
            async with claims.claim("fixture"):
                pytest.fail("A concurrent process still holds this claim")
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()
    async with claims.claim("fixture"):
        assert not path.exists()
