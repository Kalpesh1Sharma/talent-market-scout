# Talent Market Scout

Scout turns a hiring request into a market brief for recruiters and customer success teams. It gathers a scoped sample of job postings and shows how much evidence supports its demand, compensation and skills findings. Recruiters can clarify an ambiguous request and review the search plan before spending jobs API quota.

**[Live workspace](https://talent-market-scout-2jxx.onrender.com)** · [Local setup](#run-locally) · [Architecture write-up](docs/assessment-writeup.md) · [Interview guide](docs/interview-guide.md) · [Deployment](docs/deployment.md)

The repository provides a read-only catalogue and an optional interactive sandbox that runs Scout's graph on fictional evidence. The sandbox is prepared for the next reviewed deployment. Render's free service may take about a minute to wake up after idle time. [Render free service limits](https://render.com/docs/free)

![Scout's Bangalore Data Analyst brief with a synthetic evidence notice, posting counts and report version controls](docs/screenshots/demo-bangalore.png)

[Interactive sandbox and local verification](docs/sandbox.md) · [Reproducible sample runs](samples/README.md) · [Synthetic catalogue](docs/screenshots/demo-catalogue.png) · [Texas brief on mobile](docs/screenshots/demo-texas.png)

## What Scout does

- Resolves role and geography, then pauses only when clarification or plan approval is needed. Each reply continues the same thread. Private runs use durable checkpoints and sandbox runs use temporary in-memory checkpoints.
- Uses a model to propose role variants and select the next authorized job-search tool call. Scout validates the scope, deduplicates postings and applies date, locality and explicit preference filters.
- Computes demand and compensation in code, extracts skills in bounded model batches, and builds a validated report with counts, confidence, recommendations and caveats.
- Publishes versioned JSON and Markdown from the same report model. Regeneration reuses saved postings and can retry only incomplete skill extraction.
- Serves a credential-free public catalogue of fictional evidence. The Bangalore Data Analyst example has two editions and comparable compensation. The Mechanical Engineer example illustrates a clarification and limited compensation evidence. Every public example is synthetic and has no standing as genuine market research or as a genuine assessment run.
- Offers interactive Bangalore and Texas scenarios through the real graph with deterministic adapters and an isolated browser session. No live provider calls are made in the sandbox.

## Architecture

**Backend** uses Python 3.12, FastAPI, Pydantic, LangGraph, LangChain and SQLite. Adzuna implements the jobs provider interface. Gemini is the primary model and Groq is the fallback. **Frontend** uses React, TypeScript, Vite, TanStack Query and React Router. Docker packages the built workspace and API as a single Render service.

```mermaid
flowchart TD
    UI["React workspace"] --> API["FastAPI"]
    API -->|Public reports| Catalogue["Approved catalogue · SHA-256 manifest"]
    API -->|Public sandbox| Session["Cookie-owned session · in-memory checkpoint"]
    Session -->|Deterministic adapters| Init
    API -->|Private execution| Init["Initialize run"]
    Init --> Assess{"Assess request"}
    Assess -->|Ambiguous| Clarify["Clarification interrupt"]
    Clarify -->|Resume same thread| Assess
    Assess -->|Resolved| Plan["Plan search"]
    Assess -->|Unresolved or blocked| Close["Finalize collection"]
    Plan -->|Approval configured| Approve["Plan approval interrupt"]
    Plan -->|Proceed| Fetch["Select and invoke search_jobs"]
    Plan -->|Planning failure| Close
    Approve -->|Approve or valid edit| Fetch
    Approve -->|Cancel| Close
    Fetch --> Sources["Private: Adzuna · Sandbox: fictional fixtures"]
    Fetch --> Filter["Deduplicate and filter"]
    Filter --> Sufficient{"Enough retained postings?"}
    Sufficient -->|Sparse and eligible| Broaden["Broaden · at most twice"]
    Broaden --> Fetch
    Sufficient -->|Enough or stop| Close
    Close -->|Eligible| Analyse["Assess quality · demand · pay · skill batches"]
    Analyse -->|Evidence present| Report["Select evidence · validate brief"]
    Report --> Output["Finalize report · JSON and Markdown"]
    Analyse -->|No evidence| Output
    Close -->|Blocked or cancelled| Stop["End"]
```

**State and review.** The graph checkpoints typed `ScoutState` with `AsyncSqliteSaver` and synchronous durability. Each run UUID maps to a LangGraph thread. When `interrupt()` pauses execution, the API returns the current interaction ID and questions or plan. It validates reply type and scope before invoking `Command(resume=...)` on the same thread. Restarting the local backend preserves pending interactions when the checkpoint file is retained. OS file locks serialize changes per run. [State and workflow details](docs/architecture.md)

**Search planning.** The plan preserves resolved geography, explicit preferences, an inclusive date range and the target count. Partial acceptance retains valid model title variants and logs bounded rejection diagnostics. A supported, unambiguous request can fall back to its validated primary role. The model selects from a current list of allowed `search_jobs` inputs or stops after a query. The tool is a LangChain `@tool` and Scout validates the selected object before invocation. Deduplication uses provider IDs, canonical URLs and supported requisition identifiers. Suspected matches are flagged. Sparse searches can try another authorized title or extend the date window within policy. An approved window stays fixed.

**Failures and quota.** The runner distinguishes failed providers, invalid structured replies, semantic rejections and partial acceptance. Safe fallbacks are bounded. A SQLite transaction reserves Adzuna quota per page before dispatch, across runs and processes. Failed requests remain charged and an HTTP 429 latches the ledger. Scope, query and broadening limits provide additional bounds. Earlier usable results can still yield a partial brief.

## How to read a brief

| Section | Method |
| --- | --- |
| Demand | Count unique retained postings and known employers. Report 7-, 14- and 30-day counts against UTC calendar dates where the queried period supports them. |
| Compensation | Separate disclosed, estimated and unknown pay. Use complete disclosed ranges, annualize their midpoints and compute median and middle 50%. Currency conversion requires a supplied, recent rate with provenance. Disclosure and comparable counts stay visible and insufficient evidence suppresses the recommended band. |
| Skills | Use bounded Gemini or Groq batches to cite explicit phrases. Validate against the correct posting, normalize aliases, count each skill once per posting and distinguish required, preferred and unclassified mentions. Recover eligible incomplete batches at a smaller size and report coverage. |
| Confidence and outlook | Assess sample size, coverage and evidence quality separately for demand, pay and skills. The outlook uses observed posting activity and skill requirements as a proxy. Scout does not measure candidate supply or time to hire. |

The model selects from computed metric and recommendation IDs. Pydantic validates the structured output and the application reconciles denominators and evidence before rendering. Invalid or unavailable selection falls back to deterministic rules. Regeneration stages an analysis-only thread against the original collection. The latest version advances only after a ready report passes validation and preserves skill coverage. Older editions remain downloadable with `version=N`.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node 22.13+ within Node 22 or Node 24+. Open PowerShell at the repository root.

```powershell
uv sync --locked --python 3.12
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
```

### Public demo with zero credentials

To try the interactive workflow, follow the [isolated production-mode instructions](docs/sandbox.md#local-production-mode-verification). For a catalogue-only session, use the command below.

Start the same production frontend and public API locally with an isolated working directory. This command uses the shipped manifest and bypasses the local dotenv.

```powershell
$scoutRepo = $PWD.Path
$scoutRuntime = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("scout-demo-" + [guid]::NewGuid()))
Push-Location $scoutRuntime.FullName
try {
    & "$scoutRepo\.venv\Scripts\python.exe" -c "from pathlib import Path; import sys, uvicorn; from talent_market_scout.api import create_app; from talent_market_scout.settings import Settings; repo = Path(sys.argv[1]); config = Settings(_env_file=None, scout_public_demo=True, scout_public_sandbox=False, scout_enable_live=False, scout_enable_analysis_models=False, scout_demo_report_dir=repo/'demo'/'catalogue'); uvicorn.run(create_app(config, frontend_dist=repo/'frontend'/'dist'), host='127.0.0.1', port=8000)" $scoutRepo
} finally {
    Pop-Location
}
```

Open [the local catalogue](http://127.0.0.1:8000/reports) or [the public API contract](http://127.0.0.1:8000/api-contract). Vite development is also available with `npm.cmd --prefix frontend run dev`. It proxies `/api` to the local FastAPI server on port 8000.

### Private workspace

See the [controlled live walkthrough](docs/interview-guide.md#controlled-local-live-demonstration) for the PowerShell commands, an explicit approval pause, budget limits and distinct runtime files. A local saved-reports session can use `SCOUT_PUBLIC_DEMO=false`, `SCOUT_READ_ONLY=true` and both provider flags set to `false`. This mode serves private saved reports by UUID. Use it only on a trusted interface.

### Environment

Explicit settings override process variables, which override `.env`. [Configuration template](.env.example)

| Variables | Purpose |
| --- | --- |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Server-side credentials for private collection |
| `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `GROQ_API_KEY`, `GEMINI_MODEL`, `GROQ_MODEL` | Model credentials and configured model names |
| `SCOUT_PUBLIC_DEMO`, `SCOUT_PUBLIC_SANDBOX`, `SCOUT_READ_ONLY`, `SCOUT_DEMO_REPORT_DIR` | Public catalogue mode, optional temporary interactive sessions, and local saved-report access. The Docker image defaults to the bundled catalogue and sandbox. |
| `SCOUT_ENABLE_LIVE`, `SCOUT_ENABLE_ANALYSIS_MODELS`, `SCOUT_REQUIRE_APPROVAL` | Live execution, analysis models for saved runs, and pre-collection review |
| `SCOUT_DB_PATH`, `SCOUT_REPORTS_DB_PATH`, `SCOUT_BUDGET_PATH` | Separate SQLite paths for checkpoints, regenerated reports and quota |
| `ADZUNA_*_BUDGET`, `ADZUNA_HISTORICAL_REQUESTS`, `ADZUNA_MAX_REQUESTS_PER_SEARCH` | Global and per-run budget, prior spend seed for a new ledger, and page cap |
| `SCOUT_TARGET_POSTINGS`, `SCOUT_MIN_POSTINGS`, `SCOUT_MAX_QUERIES`, `SCOUT_TOOL_ROUNDS`, `SCOUT_*_RECENCY_DAYS` | Search and sufficiency bounds |
| `SCOUT_MAX_CLARIFICATIONS`, `SCOUT_SKILL_*`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | Interaction, batch size, token, concurrency and retry limits |
| `VITE_API_BASE_URL`, `PORT` | Optional frontend API origin or proxy prefix at build time, and container listen port |

## API

- **Public** provides `GET /health`, `GET /demo/reports` and `GET /runs/{run_id}/report`. Use `format=markdown` for Markdown and `download=true` for an attachment. Interactive mode adds cookie-owned `/sandbox` API routes. The public `/api-contract` page and `/openapi.json` describe the enabled routes. Private mutations return HTTP 403 before body parsing.
- **Private** uses FastAPI Swagger on `/docs`. Start with `POST /runs`, inspect the thread via `GET /runs/{run_id}` or `/pending`, and submit its current interaction ID to `POST /runs/{run_id}/resume`. Read raw retained postings and computed analysis via `/postings` and `/analysis`. Use `POST /runs/{run_id}/analyze` for an eligible saved collection, or `POST /runs/{run_id}/report/regenerate` to create another version. [Request examples](docs/interview-guide.md#controlled-local-live-demonstration)

## Tests

From the repository root after installation, run the checks below. Backend tests isolate dotenv and runtime paths, use mock providers and block external network connections. Playwright covers the private UI with mocked API calls and both public interactive scenarios against a credential-free production server.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m compileall -q src tests demo
npm.cmd --prefix frontend run test
npm.cmd --prefix frontend run typecheck
npm.cmd --prefix frontend run lint
npm.cmd --prefix frontend run build
$env:SCOUT_BROWSER_CHANNEL = 'chrome' # Alternatively install Chromium with Playwright
npm.cmd --prefix frontend run test:browser
```

## Deployment and limitations

Build and run the Docker image locally with `docker build -t scout-demo:local .` and `docker run --rm -p 127.0.0.1:8080:10000 scout-demo:local`. For Render, the included manual-deploy Blueprint selects a single Docker web service and the `/health` check. Keep public credentials unset. [Deployment guide](docs/deployment.md)

- Coverage depends on Adzuna's geographic markets, snippets, date fields, quota and visible listings. A scoped sample cannot establish market-wide counts or historical growth. Missing and estimated salaries constrain comparable pay, and sparse locations may stay below threshold.
- Interactive collection targets up to 200 postings. The skill stage partitions larger saved inputs and recovers incomplete batches. Broader markets need a larger authorized quota and an evaluation of coverage by provider and role.
- Private hosting needs authenticated access, persistent storage and a coordinated quota ledger. SQLite serves the local single-host mode. Public catalogue files are permanent across restarts. Interactive sandbox sessions expire after 15 minutes or a service restart.
- Further work would focus on evidence coverage across sources, reproducible FX datasets, stronger duplicate validation, and throughput and batch quality evaluation. Genuine sample export publication remains gated on provider permissions. [Release checklist](docs/submission-checklist.md)
