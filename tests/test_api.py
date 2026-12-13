import httpx
import pytest
from fastapi.testclient import TestClient

from talent_market_scout.api import app, create_app
from talent_market_scout.jobs import smoke
from conftest import FixtureSettings


@pytest.mark.asyncio
async def test_health():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.get("/health")
    assert result.status_code == 200
    assert result.json() == {"status": "ok"}


def test_smoke_refuses_to_run_without_explicit_flag(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["smoke"])
    with pytest.raises(SystemExit) as error:
        smoke.main()
    assert error.value.code == 2
    assert "no request was made" in capsys.readouterr().err


def test_read_only_deployment_blocks_mutations_with_live_settings(tmp_path, monkeypatch):
    def unexpected_provider(*args, **kwargs):
        pytest.fail("Read-only startup initialized a live provider.")

    monkeypatch.setattr("talent_market_scout.api.AdzunaProvider", unexpected_provider)
    monkeypatch.setattr("talent_market_scout.api.ModelRunner.from_settings", unexpected_provider)
    checkpoints = tmp_path / "checkpoints.sqlite3"
    reports = tmp_path / "reports.sqlite3"
    settings = FixtureSettings(
        scout_read_only=True, scout_enable_live=True, scout_enable_analysis_models=True,
        adzuna_app_id="fixture", adzuna_app_key="fixture", gemini_api_key="fixture",
        scout_db_path=checkpoints, scout_reports_db_path=reports,
    )
    run_id = "12345678-abcd-4321-8765-123456789abc"
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").headers["X-Scout-Mode"] == "read-only"
        assert client.post("/runs", json={"role": "Data Analyst"}).status_code == 403
        assert client.post(f"/runs/{run_id}/resume", json={
            "interaction_id": "fixture", "reply": {"type": "plan_approval", "decision": "approve"},
        }).status_code == 403
        assert client.post(f"/runs/{run_id}/analyze").status_code == 403
        assert client.post(f"/runs/{run_id}/report/regenerate").status_code == 403
        assert client.get(f"/runs/{run_id}/report").status_code == 404
    assert not checkpoints.exists()
    assert not reports.exists()


def test_built_spa_serves_deep_links_and_preserves_api_routes(tmp_path):
    (tmp_path / "index.html").write_text("<main>Scout workspace</main>", encoding="utf-8")
    (tmp_path / "scout.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "scout.js").write_text("/* Scout JS */", encoding="utf-8")
    with TestClient(create_app(FixtureSettings(scout_read_only=True), frontend_dist=tmp_path)) as client:
        for path in ("/", "/history", "/reports", "/research/test", "/research/test/report"):
            assert client.get(path).text == "<main>Scout workspace</main>"
        assert client.get("/assets/scout.js").status_code == 200
        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/scout.svg").headers["content-type"] == "image/svg+xml"
        assert client.get("/docs").status_code == 200
        assert "/runs/{run_id}/report" in client.get("/openapi.json").json()["paths"]
        assert client.get("/health").json() == {"status": "ok"}
