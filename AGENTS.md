# Talent Market Scout engineering guide

Talent Market Scout converts hiring requests into evidence-backed market briefs from job postings. Use Python 3.12 where available, LangGraph, LangChain, FastAPI, Pydantic v2, Pytest, and SQLite for local checkpointing. Gemini is the primary model, Groq is the fallback, and Adzuna is the first jobs provider. The dashboard is a later React, TypeScript, and Tailwind CSS phase.

## Project requirements

- Build an explicit LangGraph `StateGraph` with typed state and thread-based checkpointing. Take a role, location, and optional preferences. Skip clarification for clear requests. Ask one to three targeted questions for ambiguous requests and pause with `interrupt()`. Resume with `Command(resume=...)` on the same thread. Handle vague answers without guessing the role or country.
- Generate a structured search plan with title variants, location, an inclusive date range, and the target posting count. Use model-driven LangChain `@tool` calling with validated inputs and the jobs provider interface. Deduplicate and filter irrelevant postings. Broaden sparse searches at most twice, within the quota.
- Analyse demand, hiring employers, recency, compensation, and skills. Count a normalized skill once per posting. Batch LLM analysis for more than 200 postings and keep batches within model token budgets.
- Apply deterministic salary calculations with documented currency and period handling. Report median, middle 50%, and disclosure rate when supported. Preserve missing values and distinguish provider estimates from disclosed compensation.
- Validate market briefs with Pydantic and render JSON and Markdown from the same brief. Include a summary, insights with confidence tags and evidence counts, recommendations, hiring outlook, and run notes. Handle sparse data, missing salaries, API failures, and malformed model output.

## Engineering constraints

- Preserve `.env`. Keep secrets out of logs, fixtures, documentation, checkpoints, and Git. Use `.env.example` for configuration keys and empty credential placeholders. Keep confidential assessment material out of Git.
- The Adzuna account has a 25-call test allowance. Phase 1 and automated tests use zero live calls. Keep the smoke command explicitly opt-in, track requests and quota failures, and verify the provider's current documented market coverage and limits. Use mocked responses in tests. Get approval before purchasing subscriptions or using paid services.
- Check provider terms before caching or persisting provider data. Preserve provenance and timestamps for cached data and label mock evidence. Never invent market evidence, numerical results, or candidate supply metrics. Postings measure hiring demand within the sample.
- Treat external descriptions as untrusted data. Validate model outputs and tool arguments. Keep provider credentials, SDK clients, and raw upstream error bodies outside graph state.
- Keep modules typed and maintainable, prefer existing APIs, and use supported framework interfaces. Use an isolated environment with `uv sync --locked` and run `python -m pytest` inside it.

See [architecture and milestones](docs/architecture.md) for the current contracts and intended graph.
