import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
import pytest

from conftest import FixtureSettings
from talent_market_scout.api import create_app
from talent_market_scout.sandbox import BODY_BYTES, SESSION_SECONDS
from talent_market_scout.sandbox_adapters import SandboxChat

BASE = "https://sandbox.example"
ANALYST = {"role": "Data Analyst", "location": "Bangalore, India"}
ENGINEER = {"role": "Engineer", "location": "Texas, USA"}


@pytest.fixture
def sandbox_app():
    return create_app(FixtureSettings(
        scout_public_demo=True, scout_public_sandbox=True,
        scout_demo_report_dir=Path(__file__).resolve().parents[1] / "demo" / "catalogue",
    ))


def start(client, scenario):
    session = client.post("/sandbox/session", json={})
    session.raise_for_status()
    response = client.post("/sandbox/runs", json=scenario)
    response.raise_for_status()
    return response.json()


def approval(run, decision="approve"):
    return {"interaction_id": run["pending"]["interaction_id"], "reply": {"type": "plan_approval", "decision": decision}}


def answer(pending, value="Mechanical Engineer"):
    return {"interaction_id": pending["interaction_id"], "reply": {"type": "clarification", "answers": [
        {"question_id": pending["interaction"]["questions"][0]["id"], "answer": value},
    ]}}


@pytest.mark.parametrize("scenario,count,comparable", [(ANALYST, 24, 16), (ENGINEER, 10, 0)])
def test_sandbox_same_thread_and_report(sandbox_app, scenario, count, comparable):
    with TestClient(sandbox_app, base_url=BASE) as client:
        run = start(client, scenario)
        thread = run["thread_id"]
        path = f"/sandbox/runs/{thread}"
        assert client.get(path).json() == run
        assert client.post("/sandbox/runs", json=scenario).json() == run
        assert run["run"]["provider_requests"] == 0 and not run["search_attempts"]
        assert client.get(f"{path}/report").status_code == 409
        if scenario == ENGINEER:
            assert run["run"]["status"] == "awaiting_clarification"
            pending = client.get(f"{path}/pending").json()
            assert client.post(f"{path}/resume", json=answer(pending, "Civil Engineer")).status_code == 422
            resumed = client.post(f"{path}/resume", json=answer(pending))
            resumed.raise_for_status()
            run = resumed.json()
            assert run["thread_id"] == thread
            assert run["pending"]["interaction_id"] != pending["interaction_id"]
            assert run["resolved_request"]["role"] == "Mechanical Engineer"
            assert run["clarification_history"][0]["answers"][0]["answer"] == "Mechanical Engineer"
            assert client.post(f"{path}/resume", json=answer(pending)).status_code == 409
        else:
            assert run["clarification_history"] == []
        assert run["run"]["status"] == "awaiting_approval"
        assert run["search_attempts"] == []
        attempt = approval(run)
        assert client.post(f"{path}/resume", json=attempt | {"interaction_id": "wrong"}).status_code == 409
        completed = client.post(f"{path}/resume", json=attempt)
        completed.raise_for_status()
        finished = completed.json()
        assert finished["thread_id"] == thread and finished["report_status"] == "ready"
        assert finished["collection"]["duplicates"] == 1 and finished["collection"]["retained"] == count
        receipt, = finished["search_attempts"]
        assert receipt["outcome"]["origin"] == "mock" and receipt["outcome"]["requests_used"] == 0
        assert {item["provider"] for item in finished["model_attempts"]} == {"sandbox"}
        assert client.post(f"{path}/resume", json=attempt).status_code == 409
        response = client.get(f"{path}/report", params={"download": True, "version": 1})
        assert response.headers["content-disposition"].endswith('.json"') and response.headers["cache-control"] == "no-store"
        report = response.json()
        assert report["source"] == "deterministic_sandbox" and report["run_id"] == thread
        assert report["executive_summary"][0].startswith("Synthetic demonstration.")
        assert report["analysis"]["quality"]["provenance"] == {"live": 0, "cached": 0, "mock": count}
        assert report["analysis"]["skills"]["analyzed_postings"] == count
        assert report["analysis"]["compensation"]["comparable_count"] == comparable
        assert bool(report["salary_recommendation"]) == bool(comparable)
        markdown = client.get(f"{path}/report", params={"download": True, "format": "markdown"})
        assert markdown.headers["content-disposition"].endswith('.md"') and "Synthetic demonstration" in markdown.text
        assert client.get(f"{path}/report", params={"version": 2}).status_code == 404
        assert client.get(f"/runs/{thread}/report").status_code == 404


def test_sandbox_unsupported_scope_cancellation_and_public_boundaries(sandbox_app):
    with TestClient(sandbox_app, base_url=BASE) as client:
        run = start(client, ANALYST)
        path = f"/sandbox/runs/{run['thread_id']}"
        assert client.post("/sandbox/runs", json=ENGINEER).status_code == 409
        unsupported = client.post("/sandbox/runs", json={"role": "Nurse", "location": "Bangalore, India"})
        assert unsupported.status_code == 422 and "only has fictional evidence" in unsupported.json()["detail"]
        assert client.post("/sandbox/runs", json=ANALYST | {"instructions": "anything"}).status_code == 422
        edited = {"interaction_id": run["pending"]["interaction_id"], "reply": {
            "type": "plan_approval", "decision": "edit", "edits": {"target_posting_count": 2},
        }}
        assert client.post(f"{path}/resume", json=edited).status_code == 422
        cancelled = client.post(f"{path}/resume", json=approval(run, "cancel")).json()
        assert cancelled["run"]["status"] == "cancelled" and cancelled["search_attempts"] == []
        assert client.get(f"{path}/report").status_code == 409

        private = f"/runs/{uuid4()}"
        for route in ("/runs", f"{private}/resume", f"{private}/analyze", f"{private}/report/regenerate"):
            assert client.post(route, content=b"{").status_code == 403
        assert client.get("/health").headers["X-Scout-Mode"] == "public-sandbox"
        catalogue = client.get("/demo/reports").json()
        assert len(catalogue) == 2
        assert client.get(f"/runs/{catalogue[0]['run_id']}/report?version=1").status_code == 200
        assert client.get("/docs").status_code == 404
        assert "POST /sandbox" in client.get("/api-contract").text
        paths = client.get("/openapi.json").json()["paths"]
        assert "post" in paths["/sandbox/runs/{run_id}/resume"] and "/runs" not in paths
        assert paths["/sandbox/runs/{run_id}"]["get"]["security"] == [{"SandboxSession": []}]


def test_cookie_ownership_reset_and_expiration(sandbox_app):
    with TestClient(sandbox_app, base_url=BASE) as owner:
        cookie = owner.post("/sandbox/session", json={}).headers["Set-Cookie"]
        for part in ("__Host-scout-sandbox=", "HttpOnly", "SameSite=strict", "Secure", "Path=/"):
            assert part in cookie
        run = start(owner, ENGINEER)
        path = f"/sandbox/runs/{run['thread_id']}"
        stranger = TestClient(sandbox_app, base_url=BASE)
        assert stranger.get(path).status_code == 410
        stranger.post("/sandbox/session", json={}).raise_for_status()
        for tail in ("", "/pending", "/report"):
            assert stranger.get(path + tail).status_code == 404
        assert stranger.post(f"{path}/resume", json=answer(run["pending"])).status_code == 404
        owner.post("/sandbox/session", json={"reset": True}).raise_for_status()
        assert owner.get(path).status_code == 404
        run = start(owner, ANALYST)
        now = sandbox_app.state.sandbox.timer()
        sandbox_app.state.sandbox.timer = lambda: now + SESSION_SECONDS + 1
        assert owner.get(f"/sandbox/runs/{run['thread_id']}").status_code == 410
        assert sandbox_app.state.sandbox.sessions == {}
        assert owner.post("/sandbox/session", json={}).status_code == 200
    with TestClient(sandbox_app, base_url=BASE) as restarted:
        assert restarted.get(path, headers={"Cookie": cookie.split(";", 1)[0]}).status_code == 410


def test_body_and_session_limits(sandbox_app, monkeypatch):
    monkeypatch.setattr("talent_market_scout.sandbox.MAX_SESSIONS", 1)
    with TestClient(sandbox_app, base_url=BASE) as first:
        assert first.post("/sandbox/session", json={}, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
        assert first.post("/sandbox/session", data={"reset": "true"}).status_code == 415
        response = first.post("/sandbox/session", content=iter([b" " * BODY_BYTES, b"{}"]),
                              headers={"Content-Type": "application/json"})
        assert response.status_code == 413 and response.headers["cache-control"] == "no-store"
        first.post("/sandbox/session", json={}).raise_for_status()
        outsider = TestClient(sandbox_app, base_url=BASE)
        assert outsider.post("/sandbox/session", json={}).status_code == 429
        assert first.post("/sandbox/session", json={"reset": True}).status_code == 200
        assert len(sandbox_app.state.sandbox.sessions) == 1


@pytest.mark.asyncio
async def test_simultaneous_resume_respects_session_and_global_limits(sandbox_app, monkeypatch):
    monkeypatch.setattr("talent_market_scout.sandbox.MAX_EXECUTIONS", 1)
    entered, release = asyncio.Event(), asyncio.Event()
    generate = SandboxChat._agenerate

    async def block_search(self, messages, **kwargs):
        if kwargs["tools"][0]["function"]["name"] == "search_jobs":
            entered.set()
            await release.wait()
        return await generate(self, messages, **kwargs)

    monkeypatch.setattr(SandboxChat, "_agenerate", block_search)
    transport = httpx.ASGITransport(app=sandbox_app)
    async with (
        sandbox_app.router.lifespan_context(sandbox_app),
        httpx.AsyncClient(transport=transport, base_url=BASE) as first,
        httpx.AsyncClient(transport=transport, base_url=BASE) as second,
    ):
        runs = []
        for client in (first, second):
            (await client.post("/sandbox/session", json={})).raise_for_status()
            runs.append((await client.post("/sandbox/runs", json=ANALYST)).json())
        paths = [f"/sandbox/runs/{run['thread_id']}/resume" for run in runs]
        replies = [approval(run) for run in runs]
        task = asyncio.create_task(first.post(paths[0], json=replies[0]))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            assert (await first.post(paths[0], json=replies[0])).status_code == 409
            assert (await first.post("/sandbox/session", json={"reset": True})).status_code == 409
            assert (await second.post(paths[1], json=replies[1])).status_code == 429
        finally:
            release.set()
            response = await task
        assert response.json()["report_status"] == "ready"
        assert (await second.post(paths[1], json=replies[1])).json()["report_status"] == "ready"


def test_public_process_mode_ignores_private_settings_and_never_opens_storage(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Sandbox accessed private configuration, provider clients, or SQLite.")

    for target in ("Settings", "AdzunaProvider", "ReportService", "open_scout_service", "ModelRunner.from_settings"):
        monkeypatch.setattr(f"talent_market_scout.api.{target}", forbidden)
    monkeypatch.setattr("aiosqlite.connect", forbidden)
    monkeypatch.setenv("SCOUT_PUBLIC_DEMO", "true")
    monkeypatch.setenv("SCOUT_PUBLIC_SANDBOX", "true")
    monkeypatch.setenv("SCOUT_TARGET_POSTINGS", "inherited-invalid-value")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    (tmp_path / ".env").write_text("ADZUNA_APP_KEY=fixture", encoding="utf-8")
    with TestClient(create_app(), base_url=BASE) as client:
        run = start(client, ANALYST)
        completed = client.post(f"/sandbox/runs/{run['thread_id']}/resume", json=approval(run))
        assert completed.json()["report_status"] == "ready"
    assert [path.name for path in tmp_path.iterdir()] == [".env"]


def test_graph_deadline_expires_session_and_releases_capacity(sandbox_app, monkeypatch):
    with TestClient(sandbox_app, base_url=BASE) as client:
        run = start(client, ANALYST)
        path = f"/sandbox/runs/{run['thread_id']}"

        async def stalled(*args, **kwargs):
            await asyncio.sleep(30)

        with monkeypatch.context() as patch:
            patch.setattr("talent_market_scout.sandbox.EXECUTION_SECONDS", 0.05)
            patch.setattr(SandboxChat, "_agenerate", stalled)
            assert client.post(f"{path}/resume", json=approval(run)).status_code == 503
        assert client.get(path).status_code == 410
        assert sandbox_app.state.sandbox.executing == 0 and sandbox_app.state.sandbox.sessions == {}
        assert start(client, ENGINEER)["run"]["status"] == "awaiting_clarification"


def test_sandbox_requires_public_mode():
    with pytest.raises(ValueError, match="requires SCOUT_PUBLIC_DEMO"), TestClient(
        create_app(FixtureSettings(scout_public_sandbox=True)),
    ):
        pytest.fail("Sandbox started without the public guard.")


def test_dotenv_cannot_enable_sandbox_without_public_process_configuration(tmp_path):
    (tmp_path / ".env").write_text("SCOUT_PUBLIC_DEMO=true\nSCOUT_PUBLIC_SANDBOX=true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="public sandbox flags in the process environment"), TestClient(create_app()):
        pytest.fail("Sandbox started using private dotenv settings.")
