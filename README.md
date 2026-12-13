# Talent Market Scout

Talent Market Scout turns a hiring request into a market intelligence brief backed by a scoped collection of job postings. The run records the collection outcome, analysis coverage, and report status separately. [Architecture](docs/architecture.md)

## Run locally

From the repository root in PowerShell, use Python 3.12 and uv.

```powershell
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PWD '.uv-python'
uv sync --locked --python 3.12
$env:SCOUT_ENABLE_LIVE = 'false'
.\.venv\Scripts\python.exe -m uvicorn talent_market_scout.api:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` or check `GET /health`. Health and OpenAPI work with live execution disabled. For a live run, set `SCOUT_ENABLE_LIVE=true` before starting the server and supply the Adzuna credentials plus a Gemini or Groq key. A live run may spend quota as soon as it is started. Set `SCOUT_REQUIRE_APPROVAL=true` to pause before provider requests. Model calls still occur during assessment and planning.

## Scout workspace

Use Node 22.13 or later within the Node 22 release line, or Node 24 and later. To browse existing reports without spending provider quota, start FastAPI from the repository root in one PowerShell terminal.

```powershell
$env:SCOUT_READ_ONLY = 'true'
$env:SCOUT_ENABLE_LIVE = 'false'
$env:SCOUT_ENABLE_ANALYSIS_MODELS = 'false'
.\.venv\Scripts\python.exe -m uvicorn talent_market_scout.api:app --host 127.0.0.1 --port 8000
```

In a second terminal at the repository root, start Vite.

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

Open `http://127.0.0.1:5173`, select **Reports**, and enter the research ID. If the local checkpoint and report databases contain the corresponding runs, these links open their latest published versions.

- [Bangalore Data Analyst](http://127.0.0.1:5173/research/6b6b757b-c4a3-4e9c-b3fa-c39cbb6c1f7b/report) · `6b6b757b-c4a3-4e9c-b3fa-c39cbb6c1f7b`
- [Texas Mechanical Engineer](http://127.0.0.1:5173/research/8230238d-a7ac-4f4e-a1de-a7dcdf9f0a3c/report) · `8230238d-a7ac-4f4e-a1de-a7dcdf9f0a3c`

**Research history** and **Reports** save recently opened IDs and basic metadata in the current browser. A teammate can reopen a run on the same backend by ID. With private live execution enabled, Research history can reopen outstanding clarification and approval checkpoints. JSON and Markdown downloads use the displayed report version.

Only in a private, access-controlled environment, set `SCOUT_READ_ONLY=false`, `SCOUT_ENABLE_LIVE=true` and `SCOUT_REQUIRE_APPROVAL=true` with configured provider credentials on the server. Starting research or generating reports can use quota. Regeneration uses retained postings. The retry option reuses successful skill extraction and retries failed batches. Clearing it recomputes extraction.

### Build and deployment

Build the frontend before starting FastAPI. Run these commands from the repository root.

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
$env:SCOUT_READ_ONLY = 'true'
$env:SCOUT_ENABLE_LIVE = 'false'
$env:SCOUT_ENABLE_ANALYSIS_MODELS = 'false'
.\.venv\Scripts\python.exe -m uvicorn talent_market_scout.api:app --host 127.0.0.1 --port 8000
```

FastAPI serves the built workspace, deep links, API and `/docs` on port 8000. Deploy the build with the Python application and start the process from the repository root so it can find `frontend/dist`. Vite proxies `/api` to port 8000 in development. The production bundle uses same-origin API paths by default. An optional `VITE_API_BASE_URL` sets the public API origin or reverse-proxy prefix at build time. Keep credentials entirely in server-side settings. Prefer a same-origin reverse proxy for split deployments.

Set `SCOUT_READ_ONLY=true` explicitly in public deployments. This blocks start, resume, analysis and regeneration requests even if provider credentials or live flags are present. Use an approved demo dataset for public report access. For private evidence, protect the workspace and API behind an authenticated gateway. Before enabling private live research, enforce access and quotas at the server. Mount persistent storage for the configured checkpoint, reports and budget SQLite paths, and back it up. Ephemeral hosting can lose all three databases, and separate replicas with independent volumes do not share state or quotas.

### Frontend checks

From the repository root run the following. Browser tests intercept the API with contract-derived fixtures.

```powershell
npm.cmd --prefix frontend run test
npm.cmd --prefix frontend run typecheck
npm.cmd --prefix frontend run lint
npm.cmd --prefix frontend run build
$env:SCOUT_BROWSER_CHANNEL = 'chrome' # Use installed Chrome, or install Chromium using Playwright
npm.cmd --prefix frontend run test:browser
```

Regenerate the frontend’s API types after changing FastAPI contracts.

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; import json; from talent_market_scout.api import app; Path('frontend/.openapi.json').write_text(json.dumps(app.openapi()), encoding='utf-8')"
npm.cmd --prefix frontend run schema
```

## API

The examples below submit a real run if copied to a server with live execution enabled. The offline command in the next section demonstrates the same routes with mock data.

```powershell
$base = 'http://127.0.0.1:8000'
$body = @{ role = 'Engineer'; location = 'Texas'; reporting_currency = 'USD' } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post -Uri "$base/runs" -Body $body -ContentType 'application/json'
$id = $run.thread_id
$pending = Invoke-RestMethod "$base/runs/$id/pending"
$answer = @{
    interaction_id = $pending.interaction_id
    reply = @{ type = 'clarification'; answers = @(
        @{ question_id = $pending.interaction.questions[0].id; answer = 'Mechanical Engineer' }
    ) }
} | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post -Uri "$base/runs/$id/resume" -Body $answer -ContentType 'application/json'
Invoke-RestMethod "$base/runs/$id"
Invoke-RestMethod "$base/runs/$id/postings"
```

An omitted location can be resolved through clarification. Read each returned question and answer the questions relevant to the request. An empty answers list moves to another assessment within the clarification limit. For a plan-approval interrupt, send the current `interaction_id` and reply `{"type":"plan_approval","decision":"approve"}`, `{"type":"plan_approval","decision":"cancel"}`, or `{"type":"plan_approval","decision":"edit","edits":{"target_posting_count":30}}`. Edits can change the title variants, dates, and target within the validated constraints. A UUID identifies both the run and its checkpoint thread.

| Route | Result |
| --- | --- |
| `POST /runs` | Creates a run and returns after reporting completes or at the next human pause |
| `GET /runs/{run_id}` | Lifecycle, plans, review history, attempt history, statistics, and current interaction |
| `GET /runs/{run_id}/pending` | Current interrupt ID, type, and questions or plan |
| `POST /runs/{run_id}/resume` | Validates a reply and resumes the same thread |
| `GET /runs/{run_id}/postings` | Retained postings with provenance and collection statistics |
| `POST /runs/{run_id}/analyze` | Analyzes a finished collection in a separate analysis-only checkpoint; optional exchange-rate inputs |
| `GET /runs/{run_id}/analysis` | Computed demand, compensation, skills and evidence quality, with analysis model diagnostics |
| `GET /runs/{run_id}/report` | Validated JSON by default, or Markdown with `format=markdown`. Set `download=true` to get an attachment |
| `POST /runs/{run_id}/report/regenerate` | Stage and publish a new validated version of an existing report |

The API returns 404 for an unknown run, 409 for a stale interaction or in-flight resume, 422 for an invalid reply, and 503 when execution is unavailable.

The run response reports `collection_sufficient` independently of lifecycle status. A run can meet its evidence threshold and still be `partial` if a provider failure interrupted collection. Model attempts include diagnostic categories and schema field paths. Posting statistics distinguish removed duplicates from possible matches that remain in the evidence.

The plan always includes the validated primary role. Planning keeps valid, distinct suggestions and reports rejected titles by field path and reason. If neither model supplies usable suggestions, `planning_outcome` is `deterministic_fallback` and the plan uses the primary role alone. Approval and the model-driven jobs tool still apply.

Adzuna snippets and suspect timestamps carry quality warnings. The API preserves new records' source timestamp text and represents posting and collection instants in UTC. Up to six hours of forward skew can stay in the collection if both UTC dates are inside the plan. Future timestamps are ineligible for recency metrics.

## Analyze a saved collection

Start the API with `SCOUT_ENABLE_LIVE=false` to use the analysis-only route without enabling the jobs provider. Set `SCOUT_ENABLE_ANALYSIS_MODELS=true` and configure Gemini or Groq to extract skills and select evidence for the brief. With analysis models disabled, the route still computes demand and compensation and produces a labeled deterministic brief. Skill extraction coverage is reported as unavailable when models cannot analyze the descriptions.

```powershell
$base = 'http://127.0.0.1:8000'
$id = '<saved-run-uuid>'
Invoke-RestMethod -Method Post "$base/runs/$id/analyze"
Invoke-RestMethod "$base/runs/$id/analysis"
Invoke-WebRequest "$base/runs/$id/report?format=markdown&download=true" -OutFile market-brief.md
Invoke-WebRequest "$base/runs/$id/report?download=true" -OutFile market-brief.json
```

Supply a direct, dated rate with source information when cross-currency analysis is needed. For example, the optional request body accepts `{"exchange_rates":[{"base":"USD","quote":"INR","rate":"82","as_of":"2026-12-12","source":"Example operator-supplied rate"}]}`. The value is illustrative. The rate must be dated no more than 30 days before the saved collection reference and the quote currency must match the report currency. Otherwise, incompatible salary observations are excluded.

The analysis-only route reads the collection checkpoint and writes results to `SCOUT_REPORTS_DB_PATH`. Repeating the same options returns the saved result. Different options for the same analysis-only checkpoint return HTTP 409. Saved analysis-only results take precedence on the analysis and report routes. A run with zero retained postings can have an analysis with zero coverage and no report. Pending, cancelled, and still-processing runs return HTTP 409 on report retrieval.

## Regenerate the Bangalore report

Stop any older Scout server before starting the updated app. From the repository root, start the server with collection disabled and configured Gemini or Groq credentials. The regeneration request can call the model providers and leaves the Adzuna ledger untouched.

```powershell
$env:SCOUT_ENABLE_LIVE = 'false'
$env:SCOUT_ENABLE_ANALYSIS_MODELS = 'true'
$env:SCOUT_SKILL_BATCH_SIZE = '4'
.\.venv\Scripts\python.exe -m uvicorn talent_market_scout.api:app --host 127.0.0.1 --port 8000
```

In a second terminal, submit the regeneration request and download the new version under new filenames.

```powershell
$base = 'http://127.0.0.1:8000'
$id = '6b6b757b-c4a3-4e9c-b3fa-c39cbb6c1f7b'
$result = Invoke-RestMethod -Method Post -Uri "$base/runs/$id/report/regenerate" -ContentType 'application/json' -Body '{"retry_failed_skills":true}'
$version = $result.report_version
Invoke-WebRequest "$base/runs/$id/report?version=$version&download=true" -OutFile "bangalore-brief-v$version.json"
Invoke-WebRequest "$base/runs/$id/report?version=$version&format=markdown&download=true" -OutFile "bangalore-brief-v$version.md"
```

Omit `version` to retrieve the latest published report. Use `version=1` for the original. The default retry mode reuses successful posting extractions. Set `retry_failed_skills=false` to re-extract the full sample. A validation failure or reduced skill coverage leaves the previous publication available. Concurrent regeneration attempts for the same run return HTTP 409.

## Offline verification

```powershell
$testDir = ".pytest-tmp-$([guid]::NewGuid().ToString('N'))"
.\.venv\Scripts\python.exe -m pytest -v --basetemp="$testDir" -p no:cacheprovider
$demoDir = ".pytest-tmp-$([guid]::NewGuid().ToString('N'))"
.\.venv\Scripts\python.exe -m pytest -s tests/test_phase2_workflow.py -k demo --basetemp="$demoDir" -p no:cacheprovider
```

The demonstrations use fake LangChain models and HTTPX mock responses. Each trace is labeled `MOCK`. Tests clear inherited scout settings, run from isolated temporary directories, block external network connections, and use isolated SQLite files. Settings precedence tests set their own environment variables and dotenv paths.

## Configuration and request budget

Settings prefer process environment variables over the local `.env` file. Use [.env.example](.env.example) as the key reference.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Unset | Adzuna credentials |
| `ADZUNA_REQUEST_BUDGET` | 25 | Total account allowance for the shared ledger |
| `ADZUNA_HISTORICAL_REQUESTS` | 6 | Usage seeded once when creating a fresh ledger |
| `ADZUNA_RUN_REQUEST_BUDGET` | 6 | Attempted requests per run |
| `ADZUNA_MAX_REQUESTS_PER_SEARCH`, `ADZUNA_PAGE_SIZE` | 5, 20 | Page cap per query and configured size sent to Adzuna |
| `ADZUNA_TIMEOUT_SECONDS` | 10 | Per-page deadline |
| `GEMINI_API_KEY` or `GOOGLE_API_KEY`, `GROQ_API_KEY` | Unset | Model credentials |
| `GEMINI_MODEL`, `GROQ_MODEL` | `gemini-3.5-flash-lite`, `openai/gpt-oss-20b` | Primary and fallback model IDs |
| `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` | 30, 0 | Timeout and additional attempts per model boundary |
| `SCOUT_ENABLE_LIVE`, `SCOUT_REQUIRE_APPROVAL` | false, false | Live run opt-in and optional plan approval |
| `SCOUT_DB_PATH`, `SCOUT_BUDGET_PATH` | `.scout/checkpoints.sqlite3`, `.scout/adzuna-budget.sqlite3` | Durable graph state and account-wide request ledger |
| `SCOUT_REPORTS_DB_PATH` | `.scout/reports.sqlite3` | Separate analysis-only checkpoints |
| `SCOUT_ENABLE_ANALYSIS_MODELS` | false | Enable model calls for analysis-only runs with live collection disabled |
| `SCOUT_SKILL_BATCH_SIZE`, `SCOUT_SKILL_CONCURRENCY` | 4, 2 | Maximum postings per extraction batch and concurrent batches |
| `SCOUT_SKILL_BATCH_TIMEOUT_SECONDS`, `SCOUT_SKILL_DESCRIPTION_CHARS` | 75, 1800 | Per-batch timeout and per-description character limit |
| `SCOUT_SKILL_OUTPUT_TOKENS`, `SCOUT_SKILL_SPLIT_DEPTH` | 6144, 2 | Adapter output token limit and maximum levels of splitting after a recoverable skill failure |
| `SCOUT_MAX_CLARIFICATIONS` | 2 | Maximum clarification rounds |
| `SCOUT_TARGET_POSTINGS`, `SCOUT_MIN_POSTINGS` | 40, 20 | Collection target and sufficiency threshold |
| `SCOUT_MAX_QUERIES`, `SCOUT_TOOL_ROUNDS` | 5, 2 | Distinct executed queries per run and tool-selection turns per collection pass |
| `SCOUT_INITIAL_RECENCY_DAYS`, `SCOUT_MAX_RECENCY_DAYS` | 30, 90 | Initial date window and broadening limit |

Use the same ledger path and allowance across processes for the same Adzuna account. The existing ledger records four seeded and two subsequent attempts, leaving 19 of 25. Fresh ledgers seed six attempts by default. Changing the seed affects initial creation only. Every dispatched page attempt is charged before the call, including failed requests. Keep the ledger when recreating checkpoints and reconcile calls made outside this app before enabling live runs. A 429 blocks new reservations until the operator checks the account and clears the local latch. [Adzuna test allowance](https://developer.adzuna.com/signup/success)

```powershell
.\.venv\Scripts\python.exe -m talent_market_scout.jobs.budget
.\.venv\Scripts\python.exe -m talent_market_scout.jobs.budget --run-id $id
```

The budget command uses local SQLite only. It accepts `--clear-rate-limit` after the operator has checked the provider. The separate smoke command spends at most one request and uses the same ledger when explicitly invoked with `--live`.

This API is intended for a trusted local environment. The checkpoints include hiring inputs and posting snapshots. Verify provider terms for the intended use before retaining or publishing live posting data. [Adzuna API terms](https://developer.adzuna.com/docs/terms_of_service)
