from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
import pytest_asyncio

from conftest import FixtureSettings
from talent_market_scout.api import create_app
from talent_market_scout.demo import DemoDatasetError
from talent_market_scout.settings import Settings
from test_phase2_workflow import start


def write_manifest(directory, entries):
    (directory / "scout-demo-manifest.json").write_text(json.dumps({"reports": entries}), encoding="utf-8")


def write_report(directory, filename, report):
    content = json.dumps(report).encode()
    (directory / filename).write_bytes(content)
    return {"file": filename, "sha256": sha256(content).hexdigest()}


@pytest_asyncio.fixture
async def synthetic_report(mock_scout):
    async with mock_scout().client() as client:
        run = await start(client)
        response = await client.get(f"/runs/{run['thread_id']}/report")
        response.raise_for_status()
        report = response.json()
    assert report["analysis"]["quality"]["provenance"]["mock"] > 0
    report["analysis"]["skills"]["posting_outcomes"] = []
    for insight in report["insights"]:
        insight["posting_ids"] = []
    return report


def test_public_startup_without_credentials_and_empty_catalogue(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Public demo opened a private runtime service.")

    for name in ("AdzunaProvider", "ModelRunner", "ReportService", "open_scout_service"):
        monkeypatch.setattr(f"talent_market_scout.api.{name}", unexpected)
    monkeypatch.setenv("SCOUT_PUBLIC_DEMO", "true")
    config = Settings()
    assert config.adzuna_app_id is config.adzuna_app_key is config.gemini_api_key is config.groq_api_key is None
    with TestClient(create_app()) as client:
        assert client.get("/health").headers["X-Scout-Mode"] == "public-demo"
        assert client.get("/demo/reports").json() == []
        assert client.get(f"/runs/{uuid4()}/report").status_code == 404
        assert client.get("/docs").status_code == 404
    assert not list(tmp_path.glob(".scout*"))


def test_public_contract_describes_only_public_reads():
    with TestClient(create_app(FixtureSettings(scout_public_demo=True))) as client:
        contract = client.get("/api-contract")
        assert contract.status_code == 200
        assert "text/html" in contract.headers["content-type"]
        assert "Scout public API contract" in contract.text
        assert 'href="./openapi.json"' in contract.text
        schema = client.get("/openapi.json").json()
        assert set(schema["paths"]) == {"/health", "/demo/reports", "/runs/{run_id}/report"}
        assert all(set(methods) == {"get"} for methods in schema["paths"].values())
        assert "ResumeRequest" not in schema["components"]["schemas"]
        assert client.post("/openapi.json", content=b"{").status_code == 403

    with TestClient(create_app(FixtureSettings())) as client:
        assert client.get("/api-contract").status_code == 404
        assert client.get("/docs").status_code == 200
        assert "post" in client.get("/openapi.json").json()["paths"]["/runs"]


def test_bundled_catalogue_reports_and_downloads(tmp_path):
    catalogue = Path(__file__).resolve().parents[1] / "demo" / "catalogue"
    settings = FixtureSettings(scout_public_demo=True, scout_demo_report_dir=catalogue)
    with TestClient(create_app(settings)) as client:
        analyst, engineer = client.get("/demo/reports").json()
        assert (analyst["role"], analyst["versions"]) == ("Data Analyst", [2, 1])
        assert (engineer["role"], engineer["versions"]) == ("Mechanical Engineer", [1])
        for entry, count, comparable in ((analyst, 24, 16), (engineer, 10, 0)):
            assert entry["contains_mock_evidence"]
            path = f"/runs/{entry['run_id']}/report"
            for version in entry["versions"]:
                params = {"version": version, "download": True}
                exported = client.get(path, params=params)
                assert exported.status_code == 200
                assert exported.headers["content-disposition"].endswith('.json"')
                report = exported.json()
                analysis = report["analysis"]
                assert report["version"] == version
                assert report["executive_summary"][0].startswith("Synthetic demonstration.")
                assert analysis["quality"]["provenance"] == {"live": 0, "cached": 0, "mock": count}
                assert analysis["demand"]["unique_postings"] == count
                assert analysis["skills"]["analyzed_postings"] == count
                assert analysis["compensation"]["comparable_count"] == comparable
                assert bool(report["salary_recommendation"]) == bool(comparable)
                assert bool(report["run_notes"]["clarification_history"]) == (entry == engineer)
                markdown = client.get(path, params=params | {"format": "markdown"})
                assert markdown.status_code == 200
                assert markdown.headers["content-disposition"].endswith('.md"')
                assert "**Synthetic demonstration.**" in markdown.text
            latest = client.get(path).json()
            assert latest["version"] == entry["versions"][0]
            assert client.get(path, params={"version": 3}).status_code == 404
    assert not list(tmp_path.glob(".scout*"))


def test_public_mode_blocks_mutations_before_parsing_even_with_live_flags(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Public demo attempted a provider or storage operation.")

    for name in ("AdzunaProvider", "ModelRunner", "ReportService", "open_scout_service"):
        monkeypatch.setattr(f"talent_market_scout.api.{name}", unexpected)
    config = FixtureSettings(
        scout_public_demo=True, scout_read_only=False, scout_enable_live=True, scout_enable_analysis_models=True,
        adzuna_app_id="fixture", adzuna_app_key="fixture", gemini_api_key="fixture", groq_api_key="fixture",
        scout_db_path=tmp_path / "private.sqlite3",
    )
    run = f"/runs/{uuid4()}"
    with TestClient(create_app(config)) as client:
        for path in ("/runs", f"{run}/resume", f"{run}/analyze", f"{run}/report/regenerate"):
            response = client.post(path, content=b"{invalid JSON}", headers={"Content-Type": "application/json"})
            assert response.status_code == 403
            assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert client.get(f"{run}/postings").status_code == 503
        assert client.get(f"{run}/analysis").status_code == 503
        assert client.get(f"{run}/report").status_code == 404


def test_demo_catalogue_and_sparse_versions_reproduce_on_restart(tmp_path, synthetic_report):
    approval = tmp_path / "approved"
    approval.mkdir()
    v1 = write_report(approval, "test-v1.json", synthetic_report)
    latest = synthetic_report | {"version": 3}
    v3 = write_report(approval, "test-v3.json", latest)
    unlisted = uuid4()
    write_report(approval, "unlisted.json", synthetic_report | {"run_id": str(unlisted)})
    write_manifest(approval, [v3, v1])
    runtime = tmp_path / "public-runtime"
    runtime.mkdir()
    config = FixtureSettings(
        scout_public_demo=True, scout_demo_report_dir=approval,
        scout_db_path=runtime / "checkpoints.sqlite3",
        scout_reports_db_path=runtime / "reports.sqlite3",
        scout_budget_path=runtime / "budget.sqlite3",
    )
    path = f"/runs/{latest['run_id']}/report"

    for _ in range(2):
        with TestClient(create_app(config)) as client:
            entries = client.get("/demo/reports").json()
            assert len(entries) == 1
            assert entries[0]["run_id"] == latest["run_id"]
            assert entries[0]["versions"] == [3, 1]
            assert entries[0]["contains_mock_evidence"] is True
            assert client.get(path).json() == latest
            assert client.get(path, params={"version": 1}).json() == synthetic_report
            assert client.get(path, params={"version": 2}).status_code == 404
            response = client.get(path, params={"download": True, "format": "markdown", "version": 1})
            assert response.status_code == 200
            assert response.headers["content-disposition"].endswith('.md"')
            assert "mock evidence" in response.text.lower()
            response = client.get(path, params={"download": True, "format": "json"})
            assert response.status_code == 200 and response.json() == latest
            assert response.headers["cache-control"] == "no-store"
            assert client.get("/unlisted.json").status_code == 404
            assert client.get(f"/runs/{unlisted}/report").status_code == 404
    assert list(runtime.iterdir()) == []


@pytest.mark.parametrize("problem", ("missing", "invalid", "path", "unreadable", "digest", "duplicate", "oversized", "trace"))
def test_configured_bad_demo_data_fails_startup(tmp_path, synthetic_report, problem):
    report = write_report(tmp_path, "test.json", synthetic_report)
    manifest = tmp_path / "scout-demo-manifest.json"
    if problem == "invalid":
        manifest.write_text("{invalid manifest", encoding="utf-8")
    elif problem == "path":
        write_manifest(tmp_path, [report | {"file": "../test.json"}])
    elif problem == "unreadable":
        write_manifest(tmp_path, [report | {"file": "missing.json"}])
    elif problem == "digest":
        write_manifest(tmp_path, [report | {"sha256": "0" * 64}])
    elif problem == "duplicate":
        write_manifest(tmp_path, [report, report])
    elif problem == "oversized":
        (tmp_path / "test.json").write_bytes(b" " * (512 * 1024 + 1))
        write_manifest(tmp_path, [report])
    elif problem == "trace":
        synthetic_report["insights"][0]["posting_ids"] = ["synthetic-private-id"]
        write_manifest(tmp_path, [write_report(tmp_path, "test.json", synthetic_report)])

    config = FixtureSettings(scout_public_demo=True, scout_demo_report_dir=tmp_path)
    with pytest.raises(DemoDatasetError), TestClient(create_app(config)):
        pytest.fail("Public demo started with invalid deployment data.")


def test_demo_static_deep_links_and_private_catalogue_boundary(tmp_path):
    dist = tmp_path / "frontend"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<main>Scout demo</main>", encoding="utf-8")
    with TestClient(create_app(FixtureSettings(scout_public_demo=True), frontend_dist=dist)) as client:
        for path in ("/", "/reports", f"/research/{uuid4()}/report"):
            response = client.get(path)
            assert response.text == "<main>Scout demo</main>"
            assert "script-src 'self'" in response.headers["content-security-policy"]
        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/.env").status_code == 404

    with TestClient(create_app(FixtureSettings())) as client:
        assert client.get("/demo/reports").status_code == 404
        response = client.get("/runs/do-not-reflect-this/report")
        assert response.status_code == 422
        assert "do-not-reflect-this" not in response.text
