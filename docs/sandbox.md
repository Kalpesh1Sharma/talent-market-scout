# Interactive public sandbox

The public landing page offers **Try interactive demo** and **Explore saved market briefs**. The first runs Scout's real LangGraph workflow with fictional input. The second opens the permanent, hash-verified catalogue. Sandbox reports are separate from the catalogue and from private research history.

![Scout public landing page with interactive demo and saved brief links](screenshots/sandbox-landing.png)

[Bangalore plan approval](screenshots/sandbox-approval.png) · [Texas clarification on mobile](screenshots/sandbox-clarification-mobile.png) · [Generated Bangalore brief](screenshots/sandbox-report.png)

| Scenario | What happens |
| --- | --- |
| Data Analyst · Bangalore, India | Assessment goes directly to approval. The synthetic search supplies 24 unique postings after deduplication. Sixteen comparable salary observations support an indicative INR band. |
| Engineer · Texas, USA | LangGraph pauses to ask for a discipline. Choose Mechanical Engineer to continue on the same thread, then approve or cancel. The synthetic search retains 10 unique postings and has no comparable salary sample. |

The inputs accept the two scenarios and a few spelling variants. Plan review offers approval and cancellation. The sandbox uses fixed fixture scopes, supports one report version per run, and rejects unsupported roles, locations, preferences and plan edits. Download JSON or Markdown before the temporary session expires. All public evidence is fictional.

## Isolation and resource limits

The private runner still uses SQLite checkpoints, Adzuna and the configured Gemini or Groq adapters. A sandbox run uses the same `ScoutWorkflow`, `ScoutService`, `interrupt()`, `Command(resume=...)`, validated `search_jobs` tool and `MarketWorkflow`. A local LangChain adapter returns structured decisions and extracts required and preferred skills from authored phrases. The graph validates the phrases, deduplicates the synthetic search results and computes the report. Session-local `InMemorySaver` holds the checkpoints and generated report, and the report route reads the ready brief from that state.

| Limit | Behavior |
| --- | --- |
| Session ownership | A server-generated 256-bit token lives in an `HttpOnly`, `SameSite=Strict` cookie. HTTPS uses a host-only `Secure` cookie. Plain HTTP uses a separate loopback-only cookie policy. The run UUID alone cannot authorize access. Owner operations require a current session cookie and matching run UUID. [Cookie attributes](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie) |
| Lifetime | 15 minutes from session creation. A periodic sweep checks every 30 seconds, and requests check expiration immediately. Reset replaces the session and its report. A process restart or Render Free spin-down discards all sandbox data. [Render Free service limits](https://render.com/docs/free) |
| Capacity | One run per session, up to 24 sessions and two simultaneous graph executions per process. Writes for one session are serialized. Repeated starts for the same scenario return the same run, and a consumed interaction ID returns 409. The server returns 429 at capacity. |
| Request bodies | Only the three sandbox POST routes accept writes. They require JSON and reject cross-origin browser submissions. Streaming bodies are capped at 4 KiB and must finish within five seconds. The scope API accepts only role and location, and replies must match the current graph interrupt. |
| Graph execution | Ten seconds per start or resume, 32 graph steps per invocation, two clarification rounds, one synthetic search and up to 25 fixture rows. Skill batches have at most eight rows, one active batch and no child-batch retries. A timeout invalidates the affected session and releases its slot. |
| Private boundary | Set both public flags as process variables. The public process reads only public deployment settings, bypasses `.env`, and starts without credentials or private storage. Sandbox execution disables model tracing. Public private-API mutations are rejected before body parsing. Sandbox and catalogue responses use `Cache-Control: no-store`. |

The sandbox is designed for a single process. Anonymous visitors share the capacity limits, and a fresh session may have to wait for a slot. Private live use remains in a separate configuration. The sandbox exposes neither raw posting search endpoints nor live provider configuration.

## Local production-mode verification

From a fresh PowerShell terminal at the repository root, build the frontend and run FastAPI from a temporary working directory. The app will serve the production bundle on port 8080.

```powershell
uv sync --locked --python 3.12
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build

$scoutRepo = $PWD.Path
$scoutRuntime = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("scout-sandbox-" + [guid]::NewGuid()))
$env:SCOUT_PUBLIC_DEMO = 'true'
$env:SCOUT_PUBLIC_SANDBOX = 'true'
$env:SCOUT_DEMO_REPORT_DIR = Join-Path $scoutRepo 'demo\catalogue'
$env:SCOUT_ENABLE_LIVE = 'false'
$env:SCOUT_ENABLE_ANALYSIS_MODELS = 'false'
Push-Location $scoutRuntime.FullName
try {
    & "$scoutRepo\.venv\Scripts\python.exe" -c "from pathlib import Path; import sys, uvicorn; from talent_market_scout.api import create_app; uvicorn.run(create_app(frontend_dist=Path(sys.argv[1])), host='127.0.0.1', port=8080, access_log=False)" "$scoutRepo\frontend\dist"
} finally {
    Pop-Location
}
```

1. Open [the local landing page](http://127.0.0.1:8080/) and choose **Try interactive demo**. Pick Bangalore, start research, approve, open the brief and download JSON. Check the synthetic label and compensation band.
2. Choose **Try another scenario** from the brief and start Texas. Reload while the question is open. Choose **Mechanical Engineer**, submit, confirm the URL still has the same run UUID, and approve. Open the brief, verify the compensation limitation and download Markdown.
3. Open the run URL in a private browser window. It should offer a fresh demo. Return to the original window and browse **Reports** to check the permanent catalogue. Follow **Inspect the public API contract** to check the sandbox operations and cookie requirements.
4. Stop FastAPI with `Ctrl+C` and check `(Get-ChildItem -Force -LiteralPath $scoutRuntime.FullName).Count`. Expect `0`.

The five Playwright tests include two scenarios against the built application and an isolated FastAPI process. The runner uses the repository `.venv` by default. Set `SCOUT_TEST_PYTHON` to a different interpreter path if that environment has the locked dependencies installed.

## Deployment after review

Keep the existing single Render Docker service. When authorized, build from the reviewed revision with `SCOUT_PUBLIC_DEMO=true`, `SCOUT_PUBLIC_SANDBOX=true`, `SCOUT_READ_ONLY=true` and both live provider flags set to `false`. Leave provider credentials and private databases out of the service. The existing Docker image includes the catalogue and the Blueprint uses manual deployment. After the release, verify `X-Scout-Mode: public-sandbox` on `/health` and repeat the two browser scenarios. To restore the catalogue-only mode, set `SCOUT_PUBLIC_SANDBOX=false` and restart the service. [Deployment guide](deployment.md#render)
