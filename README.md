# Talent Market Scout

Talent Market Scout turns a hiring request into a scoped collection of attributable job postings. Phase 2 ends with collection statistics, a search audit trail, and the retained postings. Phase 3 will use that evidence for market analysis and brief generation. [Architecture](docs/architecture.md)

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
| `POST /runs` | Creates a run and returns after collection stops or the next human pause |
| `GET /runs/{run_id}` | Lifecycle, plans, review history, attempt history, statistics, and current interaction |
| `GET /runs/{run_id}/pending` | Current interrupt ID, type, and questions or plan |
| `POST /runs/{run_id}/resume` | Validates a reply and resumes the same thread |
| `GET /runs/{run_id}/postings` | Retained postings with provenance and collection statistics |

The API returns 404 for an unknown run, 409 for a stale interaction or in-flight resume, 422 for an invalid reply, and 503 when execution is unavailable.

The run response reports `collection_sufficient` independently of lifecycle status. A run can meet its evidence threshold and still be `partial` if a provider failure interrupted collection. Model attempts include diagnostic categories and schema field paths. Posting statistics distinguish removed duplicates from possible matches that remain in the evidence.

The plan always includes the validated primary role. Planning keeps valid, distinct suggestions and reports rejected titles by field path and reason. If neither model supplies usable suggestions, `planning_outcome` is `deterministic_fallback` and the plan uses the primary role alone. Approval and the model-driven jobs tool still apply.

Adzuna snippets and suspect timestamps carry quality warnings. The API preserves new records' source timestamp text and represents posting and collection instants in UTC. Up to six hours of forward skew can stay in the collection if both UTC dates are inside the plan. Future timestamps are ineligible for recency metrics.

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
