# Talent Market Scout

Talent Market Scout is a human-in-the-loop hiring market intelligence project. Phase 1 supplies the schemas, provider integrations, and a FastAPI liveness endpoint. [Architecture and milestones](docs/architecture.md)

## Run locally

From the repository root in PowerShell, use Python 3.12 and [uv](https://docs.astral.sh/uv/). The first two lines reuse the workspace-local Python installation and cache used during development.

```powershell
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PWD '.uv-python'
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
uv sync --locked --python 3.12
.\.venv\Scripts\python.exe -m uvicorn talent_market_scout.api:app --host 127.0.0.1 --port 8000
```

In another terminal, run `Invoke-RestMethod http://127.0.0.1:8000/health`. The response is `{"status":"ok"}`. The endpoint requires zero credentials and makes zero provider requests.

Run the offline unit tests with `.\.venv\Scripts\python.exe -m pytest`. The Adzuna tests use HTTPX mock responses. The chat-client test constructs both clients with fixtures and leaves them uninvoked.

## Environment

Settings read `.env` from the working directory, with process environment variables taking precedence. For fresh checkouts with no `.env`, use [the example](.env.example) as the template. Keep credentials in the ignored local file or the process environment.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Unset | Required for Adzuna access |
| `ADZUNA_REQUEST_BUDGET` | `25` | Maximum attempted requests across searches on one provider instance. Set to `0` to disable requests |
| `ADZUNA_MAX_REQUESTS_PER_SEARCH` | `5` | Maximum pages attempted for a single search |
| `ADZUNA_PAGE_SIZE` | `20` | Requested page size, capped by the search's posting limit |
| `ADZUNA_TIMEOUT_SECONDS` | `10` | Deadline for each page request |
| `GEMINI_API_KEY`, `GOOGLE_API_KEY` | Unset | Gemini Developer API key, with `GOOGLE_API_KEY` as an alias |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini primary model |
| `GROQ_API_KEY` | Unset | Groq key |
| `GROQ_MODEL` | `openai/gpt-oss-20b` | Groq fallback model |
| `LLM_TIMEOUT_SECONDS` | `30` | Model client timeout |
| `LLM_MAX_RETRIES` | `0` | Additional attempts per model client call, allowed range 0–3 |

The local budget resets with each provider instance. Set it to the remaining account allowance before any live testing. The smoke command starts a new instance and caps that invocation at one request. Only run the following command when you intend to spend one of the account's test calls.

```powershell
.\.venv\Scripts\python.exe -m talent_market_scout.jobs.smoke --live --country gb --keywords "software engineer"
```

The smoke check prints counts and the stop reason. The required `--live` flag controls whether the CLI loads settings and attempts a search.
