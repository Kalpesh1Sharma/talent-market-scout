# Architecture

## Implemented workflow

```mermaid
flowchart TD
    START --> A[initialize_run]
    A --> B[assess_request]
    B -->|Ambiguous and rounds remain| C[clarify_request]
    C -->|Resume same thread| B
    B -->|Clear| D[plan_search]
    B -->|Assessment failed or input insufficient| J[collection_complete]
    D -->|Approval enabled| E[approve_search_plan]
    D -->|Approval disabled| F[fetch_postings]
    D -->|Planning failed| J
    E -->|Approve or edit| F
    E -->|Cancel| J
    F --> G[deduplicate_and_filter]
    G --> H[assess_data_sufficiency]
    H -->|Sparse and another authorized query is possible| I[broaden_search]
    I --> F
    H -->|Sufficient evidence or terminal limit| J
    J -->|Eligible collection| Q[assess_evidence_quality]
    J -->|Cancelled or unresolved| END
    Q --> DA[analyze_demand]
    DA --> CA[analyze_compensation]
    CA --> SK[extract_skills]
    SK --> AG[aggregate_analysis]
    AG -->|Usable evidence| GB[generate_market_brief]
    AG -->|Empty evidence| FR[finalize_run]
    GB --> VB[validate_market_brief]
    VB --> FR
    FR --> END
```

| Node | Responsibility |
| --- | --- |
| `initialize_run` | Capture approval and clarification policy in the thread and initialize counters |
| `assess_request` | Validate a structured model assessment against the request, answers, and provider coverage. Preserve original request and record a grounded resolution or questions |
| `clarify_request` | Interrupt with structured questions, stable question IDs, suggested choices, and request context. Record validated answers on resume |
| `plan_search` | Validate each proposed title independently, preserve the primary role, and construct the plan with the resolved market, preferences, configured dates, and target |
| `approve_search_plan` | Interrupt with the proposed plan. Record approval, validated edits, or cancellation |
| `fetch_postings` | Offer only current authorized queries to the tool-bound model. Execute validated tool messages and capture typed outcomes |
| `deduplicate_and_filter` | Compute a retained snapshot and a reason for each irrelevant unique posting |
| `assess_data_sufficiency` | Compare retained postings with the configured minimum, capped by the plan's target |
| `broaden_search` | Record a revision and offer unused variants or a wider permitted date range |
| `collection_complete` | Persist the collection status, failure, reference time, and sufficiency before analysis |
| `assess_evidence_quality` | Record provenance, scope, provider failures, potential duplicates, and description coverage |
| `analyze_demand`, `analyze_compensation` | Compute deterministic posting and salary metrics |
| `extract_skills` | Checkpoint grounded mentions, successful batches, failures, and analysis model diagnostics |
| `aggregate_analysis` | Combine the intermediate results and calculate coverage and confidence |
| `generate_market_brief`, `validate_market_brief` | Select evidence, validate references and computed values, and render the structured report |
| `finalize_run` | Persist the report status independently of collection |

## State and human interactions

`ScoutState` uses typed channels carrying Pydantic models for the original and resolved hiring request, reporting currency, clarification answers, pending interaction, original and approved plan, active plan revisions, executed queries, raw normalized postings, retained postings, exclusion counts, retries, and model diagnostics. `RunMetadata` stores timestamps, provider request consumption, and status. Terminal statuses are `collection_complete`, `partial`, `insufficient_evidence`, `insufficient_input`, `cancelled`, and `failed`.

The service uses `AsyncSqliteSaver` with synchronous durability at each graph step and an explicit serializer allowlist limited to project models and enums. The run UUID is the LangGraph thread ID. Questions and plans are checkpointed by upstream nodes. The interaction nodes call LangGraph `interrupt()` as their first observable action. The API validates the reply against the persisted interrupt ID, then calls `Command(resume={interrupt_id: reply})`. LangGraph replays the interaction node and gives it the reply. This works when a new app instance opens the same checkpoint database. [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) · [SQLite checkpointer](https://reference.langchain.com/python/langgraph.checkpoint.sqlite)

Each start, resume, or report publication holds an OS file lock for that run and database. The lock releases when the descriptor closes, including on process exit. Independent threads can run concurrently. Concurrent resumes and stale interrupt IDs return conflicts. An invalid reply is rejected before advancing the checkpoint. Blank answer text is invalid. Empty or incomplete answer lists are allowed and the graph reassesses within the clarification cap. If the model still identifies missing essential scope at the cap, the run ends as `insufficient_input`.

## Model and tool boundaries

Gemini is tried first, then Groq. The installed integrations use native JSON Schema for Gemini and function calling for Groq by default. Phase 2.1 asks the planning model for title variants only. The application copies the resolved role, market and preferences, applies the configured date range and target, and explains the actual search. This removes date, enum, and optional-field echoes from the model boundary. Both saved Phase 2 runs recorded a Gemini planning `invalid_response` followed by a successful Groq attempt. Those checkpoints contain no details that identify the specific parsing or validation failure. [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output) · [LangChain Gemini integration](https://docs.langchain.com/oss/python/integrations/chat/google_generative_ai)

Planning normalizes and deduplicates proposed titles using the same normalization as query identity. The primary role is always first. Rejected suggestions retain their original draft indexes in diagnostics. With no specified seniority, the plan keeps the broad primary title and drops level-specific variants. With an explicit level, it preserves the preference and drops conflicting titles. The relevance filter applies the existing seniority check to collected postings.

An accepted subset is recorded as `partial_variant_acceptance` in the run and `partial_acceptance` on the successful model attempt. If a backend supplies no usable titles, the normal bounded fallback can try the next backend. When both fail to supply usable titles, a resolved and supported request can use `deterministic_fallback` with the validated primary role alone. This plan still follows the approval and cancellation path and requires a valid model-issued tool call to collect postings.

The invocation layer distinguishes provider errors, structured parsing and schema errors, semantic scope errors, and invalid tool calls. Exhausted model attempts produce `model_unavailable` for provider failures, `invalid_model_response` for invalid replies, or `semantic_validation_failed` for replies that fail scope checks. If failure types are mixed, the terminal error reflects the most specific validation stage. Diagnostics contain bounded error categories, schema-owned paths, and HTTP status when available. Response text, input values, upstream error bodies, and headers stay out of diagnostics. SDK retries stay disabled and the invocation layer retries transient failures within its configured limit.

Every search selection comes from `bind_tools()` and an AI tool-call message. The graph requires a single valid call with an exact authorized title, country, locality, page-age filter, and target. Repeated queries are removed from the authorization set. The async LangChain `@tool` returns a `ToolMessage` with compact JSON in its content and a typed result in its artifact. Only the compact result is sent back to the model when another selection is needed. The graph collects postings from the artifact. It never feeds provider descriptions into the tool-selection prompt. Fallback reruns only model selection and cannot replay a completed provider call. [LangChain tools](https://docs.langchain.com/oss/python/langchain/tools)

## Adzuna request protection

The adapter preserves the verified request format. It uses the configured page size, `content-type=application/json`, and the documented `what`, `where`, and relative age parameters. It preserves partial pages, records the HTTP status when a response arrives, and bounds each attempt with a timeout. Country validation uses the official search-market list. Adzuna requires credentials in query parameters, so the adapter injects them beneath HTTPX request logging and disables redirects. [Adzuna search specification](https://developer.adzuna.com/swagger/spec/test2.json)

The API and optional live smoke check share a ledger separate from checkpoints. A `BEGIN IMMEDIATE` transaction checks global and per-run balances, inserts a request reservation, and commits before HTTP dispatch. The run ID, a query hash, and page number prevent a second reservation for the same page in that thread. The initial ledger seed is idempotent. The existing ledger has four seeded attempts plus two recorded requests, leaving 19 of 25. The six-attempt default applies to fresh ledgers. Failed attempts remain charged. A persisted 429 latch blocks subsequent requests across app instances. Both the adapter's per-search cap and the graph's query cap still apply. [Adzuna test allowance](https://developer.adzuna.com/signup/success)

## Evidence selection

The primary identity is provider plus posting ID. Secondary checks compare records only within the same normalized employer, title, locality, and country. A shared listing-specific canonical URL and UTC posting date can establish identity. Tracking parameters are ignored and substantive parameters are preserved. A shared explicit requisition ID can establish identity when the dates are within seven days and at least 80% of the shorter description's four-word sequences also occur in the longer one. Conflicting requisition IDs keep vacancies distinct.

With distinct listing URLs and no corroborating identity, at least 75% overlap across the combined set of four-word sequences within seven days flags both retained postings as possible duplicates. Description comparisons require at least 24 distinct words and 15 shared four-word sequences. Known boilerplate sentences and requisition labels are excluded from the text comparison. Statistics distinguish removals by reason, flagged retained postings, and relevance exclusions. Provider-invalid rows are recorded separately.

The relevance filter checks role, geography, recency, seniority, employment, work arrangement, and required skills. It compares normalized role terms and locality, using the location hierarchy when available. Explicit preference matches require positive evidence in posting metadata, title, or, for skills, the description snippet. Missing metadata can reduce recall.

Posting and collection timestamps are normalized to UTC without changing the instant. New Adzuna records retain the exact source timestamp string. A posting with up to six hours of forward skew is flagged and eligible for retention only when both UTC dates fit the search window. Larger future discrepancies are flagged and excluded from retained postings. Use `JobPosting.recency_posted_at` for future recency calculations. It returns no value for any future or missing posting timestamp. Source dates and the raw posting records remain available for audit. The six-hour tolerance covers the largest observed forward skew of about 5.2 hours in the saved Bangalore run.

The default target is 40 postings and the default sufficiency threshold is 20 retained unique postings. A sparse run can broaden at most twice. It tries unused authorized variants first, then expands recency up to the configured cap when approval is disabled. An approved or edited plan's date window is preserved. All rounds retain the role and geography. Permanent failures, loss of valid model output, and request or query limits halt collection. Cancellation remains terminal. Usable postings with insufficient coverage or a material provider failure yield `partial` even if a later query succeeds. With zero retained postings, a material failure yields `failed`, while a sparse or budget-limited search yields `insufficient_evidence`. Evidence sufficiency, failure details, and warnings remain separately available.

## Current limits

- Phase 2 persists posting snapshots for run continuation and retrieval. It does not reuse prior runs' responses for new searches. Verify applicable retention, usage, and attribution terms before keeping or publishing live data. [Adzuna API terms](https://developer.adzuna.com/docs/terms_of_service)
- Adzuna returns description snippets and indicates predicted salaries when the flag is present. Posting records preserve the title, employer, location hierarchy, snippet, timestamps, provenance, and reported salary bounds and source. Salary period and currency stay unknown when the search payload provides no reliable metadata. [Adzuna search examples](https://developer.adzuna.com/docs/search) · [Search response schema](https://developer.adzuna.com/swagger/spec/test2.json)
- Existing checkpoints load with defaults for the added fields. Historical outcomes and aggregate counts retain their original meaning. Older postings carry the stored timestamp instant and may lack the original timestamp string. Timestamp warnings can be derived as those records load.
- Run one app version against a database at a time. The service detects old SQLite claim rows and leaves them intact because it cannot confirm their owner has exited. Operators can inspect a legacy row after stopping the previous server. New OS locks release on exit and their empty files can remain as lock markers.
- The API is synchronous through the next pause or terminal response, and it assumes trusted local access. It has no authentication, deployment configuration, or web frontend.
- Live verification of the Phase 3.1 changes and regeneration of the saved Bangalore report remain manual steps.

## Demand and compensation

Analysis uses the retained provider/posting identities and the UTC collection-finish timestamp as its stable reference. Distinct employers are grouped by case, Unicode normalization, and whitespace. Punctuation and legal suffixes are retained, and common unknown employer placeholders are excluded. Title, recognized seniority, and reported geography distributions preserve their own coverage. Recency counts use inclusive UTC calendar days ending on the reference date. A window must fit inside the effective search plan and the age coverage of a sampled query when receipts are available. Missing, future, and out-of-window dates stay separate. Reported provider matches stay attached to each query and are never added together.

Salary disclosure counts explicitly disclosed source amounts, including observations that cannot be normalized. Estimated and unknown amounts contribute only to coverage and exclusion counts. The normalization sample requires both bounds, known currency, and known period. It uses range midpoint and annual factors of 12 monthly, 52 weekly, 260 daily, and 2,080 hourly. The reporting currency comes from the request or the most common eligible currency, with alphabetical tie-breaking. An incompatible currency requires a supplied direct rate with a source and an as-of date within 30 days of the reference. The engine fetches no rates. Median and quartiles use linear interpolation at `(n−1) × p` and round to cents. One value has a descriptive median and no interquartile range. At least five comparable values and non-low compensation confidence are required for an indicative band. Missing or concentrated seniority is flagged in both the disclosed and normalized samples. Adzuna inputs with unverified currency or period remain excluded.

## Skill batches and confidence

The extraction node sorts stable posting identities and uses four postings per initial batch by default. Per-description and batch character limits bound the input. Gemini's native structured output and Groq's function calling both receive a 6,144-token limit by default. The draft keeps posting rows and grounded excerpts, with an optional string for requirement classification. A semaphore limits active batches and each batch has a deadline across both providers. The observed Bangalore report recorded generic Gemini provider errors without HTTP status and one Groq HTTP 400. Those receipts cannot establish a root cause. [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output) · [Groq API errors](https://console.groq.com/docs/errors)

Sanitized diagnostics recognize explicit authentication, quota, schema, configuration, adapter, transport, rate-limit, timeout, truncation, parsing, and validation signals. A recognizable permanent failure or rate limit skips that provider for the remaining skill batches in the run. Generic HTTP 400 errors keep their status and do not trigger speculative retries. Truncated, malformed, oversized, incomplete, or timed-out multi-posting batches can retry only unresolved postings in smaller batches. Batch splitting defaults to two levels, so a posting can be submitted in at most three batches, each with the bounded Gemini/Groq policy. Unauthorized or repeated posting IDs invalidate the batch. A successful posting never enters a child batch. This uses one checkpointed LangGraph node with asynchronous fan-out. Failure before the node checkpoint can repeat the extraction node, while collection and earlier metrics stay checkpointed.

Descriptions are untrusted. Common instruction-like fragments are filtered, titles are context only, and extracted phrases must match whole-word boundaries in the submitted description and explicitly name the skill or a listed alias. Required and preferred signals require supporting language. The aliases cover PostgreSQL/Postgres, Power BI/Microsoft Power BI, SQL/Structured Query Language, and the overlapping generic labels analytics/Data analytics. Advanced analytics stays distinct and generic. Java and JavaScript remain distinct. Each normalized skill counts once per posting. Priorities exclude generic labels and rank by frequency, explicit requirement, preference, role relevance, and contextual evidence length, with alphabetical order as the last tie-breaker. Outcomes record submitted, analyzed, failed, and missing-description postings. Per-posting quotations stay in analysis checkpoints.

Confidence describes the quality of the observed sample. Demand and compensation retain their separate coverage rules. Skill confidence is low below ten analyzed postings or 70% coverage. High requires at least 20 analyzed postings, 90% coverage, sufficient collection, no provider failure or duplicate concerns, and no failed batches. Medium covers the remaining cases at or above ten postings and 70%. Individual skill insights are low with fewer than three supporting postings and at most medium below eight. The report records the supporting count separately from the denominator.

## Grounded report and reuse

The synthesis models choose identifiers from a compact, computed evidence and action catalog. The app renders the summary, counts, labels, title, salary band and supporting metric IDs, and checks internal count and currency consistency before publishing. The second model can regenerate an invalid selection within the existing fallback policy. If both selections fail, the graph uses a deterministic selection and labels the result. JSON and Markdown are generated from the same validated object. With zero usable evidence, the graph persists analysis and an explicit `no_evidence` report status.

Outlook is an observed posting competition and requirements proxy. Directional categories require 20 retained postings, sufficient collection, no provider or suspected duplicate warnings, at least 80% recency and known-employer coverage, and a supported seven-day window. `Favourable` means at most two recent postings and five observed employers. Recent volume of five or more across at least eight observed employers supports `Competitive` at medium confidence. That volume with at least 80% skill coverage and three or more explicit requirements in at least half the analyzed postings supports `Hard to fill` at medium confidence. Other samples receive a low-confidence neutral `Competitive` outlook. These rules measure neither candidate supply nor hiring difficulty.

The analysis-only graph begins at evidence-quality assessment and has no collection nodes. The service opens the original checkpoint using SQLite read-only mode, copies the run context and retained evidence, and writes to a separate report database. Analysis re-evaluates duplicate signals over retained observations without changing saved counts, timestamps, plans, or provenance. The report presents the original and current quality counts separately and derives an executed-search description from saved receipts. [SQLite read-only URI mode](https://www.sqlite.org/uri.html#uriquery)

Regeneration stages a new version in a separate checkpoint thread. It reuses successful posting extractions by default and normalizes old aliases during aggregation. The service publishes the new version with a SQLite insert only after brief validation and a check that skill coverage has not decreased. A failed or interrupted regeneration leaves the previous version readable. Unpublished staging checkpoints stay private. The original report is version 1, including legacy checkpoints without a version field.
