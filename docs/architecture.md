# Architecture

## Phase 1 foundation

`domain.py` contains the validated request, clarification, plan, posting, analysis, and brief contracts. `state.py` defines the channels for a future LangGraph `StateGraph`. `jobs/base.py` lets the graph depend on a provider protocol and typed outcomes. `jobs/adzuna.py` owns HTTP, credential handling, translation, and pagination. `llms.py` builds configured LangChain chat clients in Gemini-then-Groq order so each node can bind tools or a structured-output schema to both clients before applying fallback. FastAPI exposes a liveness check.

## Intended LangGraph flow

```mermaid
flowchart TD
    A[Validate hiring request] --> B{Ambiguous?}
    B -->|Clear| E[Build and validate search plan]
    B -->|Ambiguous| C[Prepare one to three questions]
    C --> D[Interrupt and validate answers on resume]
    D -->|Resolved or safe assumptions| E
    D -->|Market or role still unresolved| L[Return clarification needed]
    E --> F[Model calls validated jobs tool]
    F --> G[Deduplicate and filter postings]
    G --> H{Enough usable evidence?}
    H -->|Sparse and budget remains| I[Broaden search up to twice]
    I --> F
    H -->|Enough evidence or search ended| J[Aggregate statistics and analyse batches]
    J --> K[Validate brief and render JSON and Markdown]
```

Use a stable `configurable.thread_id` for each conversation and a separate run ID for provenance. Compile with a checkpointer, using SQLite for local durable runs and an in-memory saver in tests. Checkpoint the questions before entering the clarification node. The node calls `interrupt()` with a JSON-serializable payload and resumes through `Command(resume=...)` on the same thread. LangGraph replays the node from its beginning, so avoid API calls and other side effects before the interrupt. Link answers to question IDs and validate them before they affect the plan. Test checkpoint round-trips for the typed payloads when selecting the SQLite serializer. [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) · [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence)

Resolve the role, country, and location from the request and answers. If a vague answer leaves only optional preferences open, record any assumption that affects the search. If a required value is still unresolved, surface the missing detail without spending quota. A clear request should reach planning directly. Build an inclusive date range, title variants, market, and target count. Translate the date range to Adzuna's relative age filter and enforce the exact date window locally using posting timestamps. Keep any broadening within the resolved country and record its scope.

Bind a LangChain `@tool` to the model for search. Validate tool inputs against the plan and provider coverage before dispatch, and enforce budgets in the provider independently of model behavior. Deduplicate using provider, market, and posting ID and, where justified, normalized employer, title, and location across reposts. Count only relevant, unique postings toward the evidence target. Broaden at most twice when scarcity is the cause and the budget allows it. On terminal provider errors or exhaustion, proceed with available evidence or return an explicit insufficient-evidence outcome.

## Typed state

| Field | Contents |
| --- | --- |
| `request`, `resolved_request` | Original hiring request and request after clarification |
| `clarification_history` | Question sets and answers keyed by question ID |
| `search_plan` | Validated title variants, market, date range, and posting target |
| `retries` | Search-broadening and model retry counters |
| `search_outcomes` | Per-search stop reason, origin, requests, provider count, and invalid-row count |
| `postings` | Posting records with provider, collection timestamp, and origin |
| `analysis` | Evidence counts, compensation, and employer, recency, and skill counts |
| `brief` | Validated final report |
| `run` | Run ID, status, timing, request count, and safe diagnostic notes |

Keep credentials and provider clients outside graph state. Avoid storing duplicate posting payloads in search outcomes. The graph can replace the posting channel with a deduplicated snapshot at each collection step. If analysis later uses parallel `Send` fan-out, add a reducer with explicit merge semantics for batch results.

## Adzuna contract and constraints

- The official search endpoint is `GET /v1/api/jobs/{country}/search/{page}`, with page numbers starting at 1. It accepts `what`, `where`, `max_days_old`, `results_per_page`, and date sorting. Adzuna requires `app_id` and `app_key` in the query string. The provider injects both credentials at the transport boundary, below HTTPX request logging, and leaves redirects disabled. [Search endpoint specification](https://developer.adzuna.com/swagger/spec/test2.json) · [API overview](https://developer.adzuna.com/overview)
- The search specification documents these country codes: `at`, `au`, `be`, `br`, `ca`, `ch`, `de`, `es`, `fr`, `gb`, `in`, `it`, `mx`, `nl`, `nz`, `pl`, `sg`, `us`, and `za`. It does not establish listing depth by locality. The search specification sets a minimum page size of 1 and publishes no maximum page size. The default page size of 20 is a project setting. [Search endpoint specification](https://developer.adzuna.com/swagger/spec/test2.json)
- Adzuna documents 25 test calls on its Pending Activation plan. A page request debits the local budget before dispatch, including failed or timed-out attempts. The budget applies to a single provider instance on one event loop, across concurrent searches. A provider response of 429 halts further requests on that instance. Future live runs that span restarts or workers need a shared durable budget or another way to check the account allowance. [Adzuna test plan](https://developer.adzuna.com/signup/success)
- The API supplies description snippets and a flag for Jobsworth salary estimates. The adapter preserves estimates and employer-provided salary bounds as distinct sources. It leaves salary currency and period unknown because those fields are absent from the search result schema. A missing estimate flag leaves the source unknown. [Adzuna search examples](https://developer.adzuna.com/docs/search) · [Search response schema](https://developer.adzuna.com/swagger/spec/test2.json)
- Phase 1 makes zero live requests and implements no response cache. Before retaining or reusing retrieved data, verify that the account terms permit the intended retention and use. Any later cache must preserve the original retrieval timestamp and mark cached evidence. Follow Adzuna's attribution requirements for published data and obtain any written permission required for the intended use. [Adzuna API terms](https://developer.adzuna.com/docs/terms_of_service)

## Failures and evidence rules

| Condition | Handling |
| --- | --- |
| Unsupported market or missing credentials | Fail locally. The graph can request a supported market or route to a configured alternate provider |
| Budget or rate limit exhausted | Stop requesting pages and keep previously collected postings. Record the stop reason and scope limits |
| Timeout, network failure, or HTTP error | Return a typed result with any completed pages. Budget debits still count. Route retry decisions through bounded run policy |
| Malformed response | Stop on an invalid envelope. Skip malformed rows, count them, and preserve postings with missing or invalid salary fields |
| Sparse or zero evidence | Report the sample size, limits, and unknowns. Use lower confidence for weak findings and omit unsupported insights |
| Malformed model output | Validate before use. Try a bounded repair or the configured fallback; record a partial result if evidence supports one |
| Untrusted posting content | Treat description snippets as data. Keep tool execution under graph control and validate model outputs |

Measure posting-based demand, recency, employers, and requested skills. Count each normalized skill once per posting. Report demand within the sampled scope and avoid candidate supply inferences. Treat the provider's reported search count as query metadata since counts for overlapping queries cannot be summed as unique demand.

Aggregate quantitative evidence deterministically. Compute salary disclosure rate over analysed unique postings and report the comparable subset separately. Exclude provider estimates and unknown-source salaries from disclosed-salary statistics. Normalize only with defensible currency and period data, record conversion assumptions, and compute median and middle 50% from comparable values. If the comparable sample is empty, leave quantiles null. For more than 200 postings, batch LLM analysis and also bound every batch by the configured model's token budget, allowing room for instructions and output. Use the validated brief as the source for both JSON and Markdown. Carry evidence counts, confidence, provenance, recommendations, hiring outlook, and run notes into the report.

## Milestones

1. **Phase 1** establishes the contracts, mocked tests, opt-in smoke command, and the liveness endpoint.
2. **Phase 2** implements the typed graph, SQLite checkpointing, clarification and resume, plan generation, model-driven tool calling, and bounded search. Verify clear, ambiguous, resumed, and sparse runs with fixture providers and models.
3. **Phase 3** adds deterministic aggregation, token-budgeted analysis, and evidence-backed rendering. Use the same validated brief for JSON and Markdown.
4. **Later work** can add plan approval, parallel batches via `Send`, the React and TypeScript dashboard, an execution timeline, evidence links, persistent preferences, and deployment.
