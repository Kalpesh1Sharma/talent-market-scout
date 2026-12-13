# Scout interview guide

## Walk the graph

The collection graph in [graph.py](../src/talent_market_scout/graph.py) hands eligible collections to the analysis graph in [analysis_graph.py](../src/talent_market_scout/analysis_graph.py). The analysis nodes also compile as a separate graph for saved runs and regeneration.

| Node | Responsibility and next step |
| --- | --- |
| `initialize_run` | Establish the run metadata, clarification limit, approval policy and retry counters. Continue to assessment. |
| `assess_request` | Parse a structured assessment, validate the resolved role and geography, and route to clarification, planning or terminal collection handling. |
| `clarify_request` | Interrupt with up to three focused questions. Append the validated answers and reassess. A capped series of vague replies ends as insufficient input. |
| `plan_search` | Preserve resolved scope and preferences, accept permitted distinct titles and compute an inclusive date window and target. Route to optional approval, collection, or completion on failure. |
| `approve_search_plan` | Interrupt with the plan. Approval and validated edits proceed to collection. Cancellation completes the run without collection. |
| `fetch_postings` | Let the model select a bounded `search_jobs` call from current authorized options. Capture query receipts, provenance and stop reasons. |
| `deduplicate_and_filter` | Combine accumulated results, remove confirmed duplicates, flag possible matches and enforce title, geography, date and preference scope. |
| `assess_data_sufficiency` | Compare retained count against the effective minimum. Stop when sufficient or blocked, or route to bounded broadening. |
| `broaden_search` | Try an available title or widen the date window when policy permits. Keep the original role and geography and return to fetching. |
| `collection_complete` | Finalize lifecycle status independently of sufficiency. Route eligible evidence or attempted collections to analysis and other terminal outcomes to the graph end. |
| `assess_evidence_quality` | Capture reference time, provenance, description coverage, duplicate signals and provider failure. |
| `analyze_demand` | Calculate retained count, distributions and supported recency windows. |
| `analyze_compensation` | Normalize complete disclosed pay ranges and retain exclusions, coverage and seniority bias. |
| `extract_skills` | Run bounded model batches, validate phrase evidence and recover eligible missing rows. |
| `aggregate_analysis` | Merge grounded skills, demand, pay and confidence. Route nonempty evidence to generation and empty evidence directly to finalization. |
| `generate_market_brief` | Ask a model to select computed evidence and recommendation IDs, with deterministic selection on failure. |
| `validate_market_brief` | Reconcile counts and denominators, validate selected IDs, and build the `MarketReport`. |
| `finalize_run` | Mark the report ready, failed or no evidence. |

## Likely questions

**What belongs in state?** [ScoutState](../src/talent_market_scout/state.py) retains requests, interactions, approved scope, receipts, postings, analysis and publication status as typed channels. Each node replaces complete channel values. Secrets, model and HTTP clients, and upstream error bodies stay outside the state.

**How does a pause survive a restart?** [ScoutService](../src/talent_market_scout/service.py) maps the run UUID to `configurable.thread_id` and invokes the graph with `durability="sync"`. LangGraph persists `interrupt()` and its value. The API retrieves that interrupt with `aget_state()`, checks its ID and reply schema, then sends `Command(resume={interaction_id: reply})` to the same thread. LangGraph re-enters the interrupted node. State updates and external work occur after the interrupt, so the user can refresh or reconnect without replaying collection. Starting a new thread would lose the reviewed plan and the pending task.

**How much authority does the model have?** [collection.py](../src/talent_market_scout/collection.py) exposes a LangChain tool backed by `JobsProvider`. The model receives current authorized query objects and can choose one, or stop after a tool result. Scout checks the selected title, location, date and other query fields against that list and rechecks remaining budget in the tool. Scope validation removes out-of-scope title variants and can fall back to the validated primary role. Unsupported geography and unresolved ambiguity still block collection.

**When do Gemini and Groq retry?** [ModelRunner](../src/talent_market_scout/llms.py) tries configured providers in priority order, classifies provider, parsing and scope problems, and applies bounded transient retries. A bounded fallback can handle an invalid reply. Permanent failures can disable a provider for the operation or skill pass. Deterministic planning and report selection have their own guards. Collection still requires a validated model tool decision.

**What protects the Adzuna allowance?** [RequestLedger](../src/talent_market_scout/storage.py) uses `BEGIN IMMEDIATE` and a unique run/query/page reservation before each dispatch. The ledger checks global and per-run balances, includes historical usage, and charges attempted calls even on failure. Adzuna's HTTP 429 latches subsequent calls. The graph and adapter also enforce query, per-search and broadening limits. Independent threads can run concurrently and compete for the same ledger balance safely.

**How does duplicate detection work?** [DuplicateIndex](../src/talent_market_scout/posting_identity.py) confirms repeat provider IDs, canonical posting URLs and compatible requisition IDs. It records weaker text and metadata matches as possible duplicates. Filtering and reporting preserve the distinction. Later analysis can surface additional duplicate flags while retaining the original collection counts.

**What makes compensation comparable?** [market_analysis.py](../src/talent_market_scout/market_analysis.py) uses complete positive disclosed ranges with a known currency and period. It annualizes each midpoint using documented period multipliers and uses supplied recent FX rates when needed. It computes a median and, with at least two values, interpolated quartiles. Estimated, unusable and undisclosed ranges stay in the coverage and exclusion accounting. A suggested band requires at least five comparable ranges and at least medium salary confidence.

**How are skills recovered if a batch fails?** [skills.py](../src/talent_market_scout/skills.py) batches by posting and bounded description characters, then applies a semaphore, output-token cap and deadline. Each claim needs a supporting phrase in the matching input. Required and preferred labels require explicit wording. Aliases share one count per posting. For recoverable failures, split or retry unresolved rows to a bounded depth. Regeneration can carry forward successful prior annotations. The report distinguishes unsuccessful or description-less rows from analyzed rows with no mentions.

**What do confidence labels mean?** Demand uses sample size and recency coverage. Medium starts at 10 and high at 30. Salary uses comparable ranges and their coverage. Medium starts at five and high at 20. High also requires 80% relevant coverage and clean quality flags, including no seniority bias for salary. Skills use successful extraction count and coverage, with medium at 10 and 70%, and high at 20 and 90% when collection is sufficient and batches finish cleanly. Individual insights can have lower confidence for thin evidence. Outlook is a deterministic posting-based proxy. Its neutral category carries low confidence when directional criteria fail. [Confidence implementation](../src/talent_market_scout/market_analysis.py)

**What stops invented evidence in a report?** The draft uses Pydantic lists of metric and recommendation IDs. [reporting.py](../src/talent_market_scout/reporting.py) checks every ID against the computed options, reconciles provenance and section counts, verifies comparable pay statistics and builds the final object. The model selects the emphasis. The application writes the claims and renders the validated result in both formats.

**How can regeneration fail safely?** [ReportService](../src/talent_market_scout/service.py) acquires a per-run writer claim, stages an analysis-only graph under a new checkpoint thread, then checks readiness and whether skill coverage decreased. An atomic SQLite publication record advances the latest version only after those checks pass. Read requests can still find the previously published version. A failed stage can leave an unpublished checkpoint. OS file locks release when a process closes its descriptor.

**What makes the public deployment separate?** [api.py](../src/talent_market_scout/api.py) skips provider and private report service setup in public mode. It checks read-only policy before parsing write bodies. [DemoCatalog](../src/talent_market_scout/demo.py) loads only bounded, manifest-approved bytes whose hashes and report structure match. The public contract exposes the available read operations, and an asset allowlist, same-origin CSP and unprivileged Docker user constrain the runtime. Private internet-facing hosting requires separate access control and persistent storage.

## Controlled local live demonstration

These commands are for an authorized live session. Starting a run can call Gemini or Groq immediately. Adzuna collection waits for approval. Confirm provider access, remaining allowances and the account's publication terms before running. Use one durable ledger for the account and preserve its reservations and 429 state across demonstrations. If the account already has a ledger, use its path in `$scoutLedger`. For first-time initialization, seed the ledger with all prior account requests.

In PowerShell at the repository root, with dependencies installed and the server-side credentials set in the local `.env` or inherited environment, build the app and start a loopback-only server. For a dedicated test account, the example uses a persistent interview ledger and isolates its checkpoints and reports.

```powershell
npm.cmd --prefix frontend run build
$scoutRun = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("scout-interview-" + [guid]::NewGuid()))
$scoutLedger = Join-Path $env:LOCALAPPDATA 'ScoutInterview\adzuna-budget.sqlite3'
New-Item -ItemType Directory -Force (Split-Path $scoutLedger) | Out-Null
$env:SCOUT_DB_PATH = Join-Path $scoutRun.FullName 'checkpoints.sqlite3'
$env:SCOUT_REPORTS_DB_PATH = Join-Path $scoutRun.FullName 'reports.sqlite3'
$env:SCOUT_BUDGET_PATH = $scoutLedger
if (-not (Test-Path -LiteralPath $scoutLedger)) {
    $scoutPriorUse = Read-Host 'Enter the confirmed total prior Adzuna attempts for this account'
    if ($scoutPriorUse -notmatch '^\d+$') { throw 'Enter the confirmed count before starting Scout.' }
    $env:ADZUNA_HISTORICAL_REQUESTS = $scoutPriorUse
}
$env:ADZUNA_REQUEST_BUDGET = '25' # Match the account's confirmed cap
$env:ADZUNA_RUN_REQUEST_BUDGET = '1'
$env:ADZUNA_MAX_REQUESTS_PER_SEARCH = '1'
$env:SCOUT_MAX_QUERIES = '1'
$env:SCOUT_TARGET_POSTINGS = '12'
$env:SCOUT_MIN_POSTINGS = '5'
$env:LLM_MAX_RETRIES = '0'
$env:SCOUT_PUBLIC_DEMO = 'false'
$env:SCOUT_READ_ONLY = 'false'
$env:SCOUT_REQUIRE_APPROVAL = 'true'
$env:SCOUT_ENABLE_LIVE = 'true'
$env:SCOUT_ENABLE_ANALYSIS_MODELS = 'false'
.\.venv\Scripts\python.exe -m uvicorn talent_market_scout.api:app --host 127.0.0.1 --port 8000
```

Open [the local workspace](http://127.0.0.1:8000/) for the visual walkthrough. For the same procedure at the contract level, use the following in a second PowerShell terminal. For a role supplied during the interview, change `$request` and answer the actual returned questions. A clear request can go directly to the approval step.

```powershell
$scoutBase = 'http://127.0.0.1:8000'
if ((Invoke-WebRequest -UseBasicParsing "$scoutBase/health").Headers['X-Scout-Mode'] -ne 'research') {
    throw 'Private research mode is unavailable.'
}
$request = @{ role = 'Engineer'; location = 'Texas, USA'; reporting_currency = 'USD' } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post -Uri "$scoutBase/runs" -Body $request -ContentType 'application/json' -TimeoutSec 600
$id = $run.thread_id
$run.pending.interaction | ConvertTo-Json -Depth 8
```

At a clarification pause, stop and restart Uvicorn with the same environment and database paths to demonstrate persistence. Then query the original thread. The reply loop uses the current interrupt and question IDs.

```powershell
while ($run.run.status -eq 'awaiting_clarification') {
    $pending = Invoke-RestMethod "$scoutBase/runs/$id/pending"
    $answers = @($pending.interaction.questions | ForEach-Object {
        $question = $_
        $answer = Read-Host ("$($question.question) $($question.choices -join ' / ')")
        if ($answer.Trim()) { @{ question_id = $question.id; answer = $answer } }
    })
    $reply = @{ interaction_id = $pending.interaction_id; reply = @{ type = 'clarification'; answers = $answers } }
    $run = Invoke-RestMethod -Method Post -Uri "$scoutBase/runs/$id/resume" -Body ($reply | ConvertTo-Json -Depth 8) -ContentType 'application/json' -TimeoutSec 600
}
$run.run | Format-List status, provider_requests
if ($run.run.status -ne 'awaiting_approval' -or $run.run.provider_requests -ne 0) { throw 'Expected a pre-collection approval pause.' }
$pending = Invoke-RestMethod "$scoutBase/runs/$id/pending"
$pending.interaction.plan | ConvertTo-Json -Depth 8
```

Check the plan before authorizing the one-page collection. At the prompt, enter `cancel` for a stop before jobs API dispatch.

```powershell
$decision = Read-Host 'Type approve to authorize collection, or cancel to end the run'
if ($decision -cnotin @('approve', 'cancel')) { throw 'Choose approve or cancel.' }
$reply = @{ interaction_id = $pending.interaction_id; reply = @{ type = 'plan_approval'; decision = $decision } }
$run = Invoke-RestMethod -Method Post -Uri "$scoutBase/runs/$id/resume" -Body ($reply | ConvertTo-Json -Depth 8) -ContentType 'application/json' -TimeoutSec 600
$run | Select-Object thread_id, report_status, collection, failure
if ($run.report_status -eq 'ready') { Start-Process "$scoutBase/research/$id/report" }
```

Show the report evidence counts, model decisions or partial-evidence warning. Report generation can call the configured models during live execution even with `SCOUT_ENABLE_ANALYSIS_MODELS=false`. That flag controls standalone model-enabled saved analysis. Press `Ctrl+C` to stop the server when finished. Preserve the designated ledger for the next authorized session.

## Walkthrough outline

- **0:00–0:25** — State the recruiting problem and show the read-only synthetic catalogue and its evidence labels.
- **0:25–1:20** — Trace assessment and sufficiency routing in the graph. Show the interrupt payload and the same-thread resume code. For a quota-free rehearsal, run the [mocked HITL regression](../tests/test_phase2_workflow.py).
- **1:20–2:00** — Show the allowlisted tool inputs, request ledger, and a report with comparable compensation. Switch to the Texas brief for missing pay and recorded clarification.
- **2:00–2:40** — Show source coverage, confidence, a historical edition and the two exports. Explain one limitation and one improvement you would prioritize.
