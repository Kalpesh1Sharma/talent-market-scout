# Production deployment

## Architecture and modes

One service builds React with Node 24 and serves the compiled assets, same-origin API, and SPA deep links through FastAPI on Python 3.12. The Docker build uses `npm ci` and `uv sync --locked`. Its runtime includes the application, the built workspace and the allowlisted synthetic catalogue files. The server runs as UID 10001, binds to `0.0.0.0:$PORT`, and checks `/health`. Build arguments allow overriding the constrained Node and Python images with reviewed digests for a fully pinned base. [uv Docker guide](https://docs.astral.sh/uv/guides/integration/docker/)

| Setting | Public demo | Private workspace |
| --- | --- | --- |
| `SCOUT_PUBLIC_DEMO` | `true` in Docker and Render | `false` |
| `SCOUT_PUBLIC_SANDBOX` | `true` in Docker and Render. Use `false` for catalogue-only mode. | `false` |
| `SCOUT_READ_ONLY` | `true` in deployment configuration. Public demo enforces it independently. | `true` to browse saved evidence or `false` to permit writes |
| `SCOUT_ENABLE_LIVE` | `false` | Enable only for authenticated and authorized research |
| `SCOUT_ENABLE_ANALYSIS_MODELS` | `false` | Enable when private analysis requires configured models |
| `SCOUT_DEMO_REPORT_DIR` | `/app/demo/catalogue` in Docker. Override with a directory containing another approved manifest. Unset outside Docker for an empty catalogue. | Unset |
| `PORT` | Render provides it. Docker defaults to `10000`. | Set for the host or container as needed |
| Provider credentials | Omit all provider keys | Adzuna app ID and key plus a Gemini or Groq key for live research |

The public service starts without real providers or private storage. The read-only catalogue serves approved briefs. The sandbox uses its own temporary in-memory checkpointer and private mutations are rejected before body parsing. `/api-contract` links to the enabled public API schema at `/openapi.json`. Private Swagger remains at `/docs`. [Sandbox limits and verification](sandbox.md)

Local read-only mode still serves local reports by UUID. Protect the workspace and API if those reports are private. Research history is stored in the browser.

## Local Docker smoke test

From the repository root, with Docker running, start the public configuration in PowerShell.

```powershell
docker build -t scout-demo:local .
docker run --rm --name scout-demo -e PORT=10000 -p 127.0.0.1:8080:10000 scout-demo:local
```

In another terminal, verify the API and the SPA.

```powershell
$base = 'http://127.0.0.1:8080'
(Invoke-WebRequest -UseBasicParsing "$base/health").Headers['X-Scout-Mode']
(Invoke-WebRequest -UseBasicParsing "$base/reports").StatusCode
(Invoke-WebRequest -UseBasicParsing "$base/api-contract").StatusCode
$catalogue = Invoke-RestMethod "$base/demo/reports"
$catalogue | Format-Table role, versions, contains_mock_evidence
$analyst = ($catalogue | Where-Object role -eq 'Data Analyst').run_id
(Invoke-RestMethod "$base/runs/$analyst/report?version=1").executive_summary[0]
(Invoke-WebRequest -UseBasicParsing "$base/runs/$analyst/report?format=markdown&download=true").Headers['Content-Disposition']

$id = [guid]::NewGuid()
foreach ($route in @('/runs', "/runs/$id/resume", "/runs/$id/analyze", "/runs/$id/report/regenerate")) {
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "$base$route" -Method Post -ContentType 'application/json' -Body '{invalid JSON}'
        throw "Expected HTTP 403 for $route"
    } catch {
        if (-not $_.Exception.Response -or [int]$_.Exception.Response.StatusCode -ne 403) { throw }
        "HTTP 403 $route"
    }
}
(Invoke-WebRequest -UseBasicParsing "$base/research/$id/report").StatusCode
```

Expect `public-sandbox`, two catalogue entries with synthetic evidence, four HTTP 403 responses, and HTTP 200 for the contract and both SPA routes. The API returns 404 for an unknown report. In [Reports](http://127.0.0.1:8080/reports), open both reports, check their synthetic notices and download both formats. The Data Analyst brief has versions 1 and 2. In the Mechanical Engineer brief, expand **Evidence → Requests and clarification** to see the fictional question and answer. Use the [sandbox walkthrough](sandbox.md#local-production-mode-verification) to check both interactive runs.

To run the production SPA without Docker, use the existing Python environment from the [local setup](../README.md#run-locally). Run these commands from the repository root and repeat the smoke checks above.

```powershell
npm.cmd --prefix frontend run build
$scoutRepo = $PWD.Path
$scoutRuntime = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("scout-smoke-" + [guid]::NewGuid()))
Push-Location $scoutRuntime.FullName
try {
    & "$scoutRepo\.venv\Scripts\python.exe" -c "from pathlib import Path; import sys; import uvicorn; from talent_market_scout.api import create_app; from talent_market_scout.settings import Settings; repo = Path(sys.argv[1]); config = Settings(_env_file=None, scout_public_demo=True, scout_public_sandbox=True, scout_enable_live=False, scout_enable_analysis_models=False, scout_demo_report_dir=repo/'demo'/'catalogue'); uvicorn.run(create_app(config, frontend_dist=repo/'frontend'/'dist'), host='127.0.0.1', port=8080, access_log=False)" $scoutRepo
} finally {
    Pop-Location
}
```

## Initialize approved reports

The bundled catalogue contains only original fictional fixtures. To rebuild its reviewed JSON editions and manifest, run `.\.venv\Scripts\python.exe demo/build_catalogue.py` and review the resulting diff. The generator uses deterministic analysis, skill aggregation and report building with authored evidence. Git preserves LF bytes for the manifest and reports across platforms.

For another dataset, keep candidate reports outside the source tree and build context. Review a separate publication copy of each JSON export. Keep its run UUID, version, aggregates, dates, and evidence provenance. Set `analysis.skills.posting_outcomes` and each `insights[].posting_ids` to empty lists in the publication copy. The loader rejects per-posting traces, duplicate run and version pairs, inconsistent aggregate evidence, and data that differs from the approved SHA-256 digest. It loads up to 12 report versions of up to 512 KiB each. Employer labels, free text, and diagnostic summaries still require review.

Place the reviewed JSON files in a dedicated directory after approval. Use simple ASCII basenames with letters, digits, underscores, and hyphens, followed by `.json`. In this example `approved-role-v2.json` represents an already-reviewed export.

```powershell
$approved = (Resolve-Path '.\approved-scout-demo').Path
$files = @('approved-role-v2.json')
$entries = @($files | ForEach-Object {
    @{
        file = $_
        sha256 = (Get-FileHash -LiteralPath (Join-Path $approved $_) -Algorithm SHA256).Hash.ToLowerInvariant()
    }
})
$manifest = @{ reports = $entries } | ConvertTo-Json -Depth 4
[IO.File]::WriteAllText((Join-Path $approved 'scout-demo-manifest.json'), $manifest, [Text.UTF8Encoding]::new($false))
docker run --rm --name scout-demo -p 127.0.0.1:8080:10000 --mount "type=bind,source=$approved,target=/approved-reports,readonly" -e SCOUT_DEMO_REPORT_DIR=/approved-reports scout-demo:local
```

An unset directory gives an empty catalogue. A configured directory requires a valid manifest, which may contain an empty `reports` array. An invalid entry prevents startup. The app reloads the catalogue on restart, retains each installed version, and generates Markdown from the JSON. Operators can install a later version by itself.

For potential publication of genuine provider evidence, use the [submission checklist](submission-checklist.md) after confirming permission for the report and downloadable derivatives. Approve the exact bytes and required attribution before adding their digest. [Adzuna API Terms of Service](https://developer.adzuna.com/docs/terms_of_service)

## Render

1. When authorized to deploy, make the reviewed repository available to Render. Create a Blueprint using `render.yaml`, or create a Docker web service with the same settings.
2. Verify the plan is Free before applying. The Blueprint selects the repository-root Dockerfile, `/health`, and manual deployments. Keep the public safety flags and omit provider keys and disks. [Blueprint reference](https://render.com/docs/blueprint-spec)
3. Check `/health` for the `public-sandbox` header, open `/reports` to verify the two bundled synthetic examples, and follow the `/api-contract` link. Keep the image's `SCOUT_DEMO_REPORT_DIR` value to use the bundled examples. Repeat the two interactive scenarios from the landing page. `SCOUT_PUBLIC_SANDBOX=false` restores catalogue-only mode. The process binds to Render’s supplied `PORT`. [Render ports](https://render.com/docs/web-services#port-binding) · [Health checks](https://render.com/docs/health-checks)
4. To replace the bundled examples with a separately approved dataset, upload the exact reviewed JSON files and manifest through **Environment → Secret Files** within Render’s combined 1 MB limit. Set `SCOUT_DEMO_REPORT_DIR=/etc/secrets` and redeploy. Scout runs as a non-root user in group 1000 so it can read Render’s runtime secret files. The loader reads only the manifest and named files. [Render secret files](https://render.com/docs/configure-environment-variables#secret-files) · [Docker secrets](https://render.com/docs/docker-secrets#accessing-secret-files-at-runtime)

Free services can spin down after 15 idle minutes and take around a minute to start again. Scout rebuilds the catalogue from the seed files at startup. Temporary sandbox sessions disappear at restart. Browser-local private research history is independent of server restarts. [Render free service limits](https://render.com/docs/free)

### Private live hosting

Use a separate deployment with `SCOUT_PUBLIC_DEMO=false`, `SCOUT_PUBLIC_SANDBOX=false` and `SCOUT_READ_ONLY=false`. Keep credentials in server-side runtime configuration. Require authentication and authorization at a gateway that protects every API route and report download. Limit request bodies and traffic at that gateway and retain the application-level provider budget. Set `SCOUT_REQUIRE_APPROVAL=true` to pause before jobs collection. Use persistent storage and backups for the checkpoints, report database, and budget ledger. Docker defaults those paths to `/var/lib/scout`, which requires a writable persistent mount for UID 10001 in private mode. Keep local SQLite files and their companion files together. Hosted replicas need a durable shared state and quota design.

## Security review and troubleshooting

| Finding | Mitigation |
| --- | --- |
| The local read-only API can retrieve private reports by UUID | Public demo uses the explicit catalogue and never initializes the private report service. |
| FastAPI could read the body before invoking a write guard | The HTTP boundary rejects write methods before parsing, with the route-level guard retained as well. |
| Validation errors could reflect submitted values | Error responses keep field diagnostics and elide input values and exception context. |
| Local files and credentials are beside the code | The build context is allowlisted and runtime copies are scoped. No provider credentials are required for the demo. |
| Public HTML and downloads need a browser security boundary | The demo sets a same-origin content security policy, denies framing, suppresses referrers, and serves assets only from explicit build paths. Inline CSS supports charts and dialog scroll locking. Inline scripts stay blocked. |
| Public requests and startup need resource bounds | Public write bodies are refused at the HTTP boundary. The container limits HTTP concurrency, incomplete HTTP events, and keepalive time. Seed files are bounded by number and size. Private writes need gateway body-size and traffic limits. |

The local review compared tracked files and reachable Git blobs against common credential patterns and current provider credential values without printing them. It found no matches or tracked runtime databases, `.env`, or assessment PDFs. This targeted check leaves obfuscated secrets and a full dependency vulnerability inventory outside scope. Both dependency sets use lockfiles. Container request access logs are disabled to avoid logging report query strings.

- **Catalogue empty** — Check `X-Scout-Mode` and the configured directory setting. Leaving the directory unset outside the Docker image intentionally starts without reports.
- **Sandbox unavailable** — Check that both public flags are set and that the session cookie is accepted on the same host. A restarted service or expired session requires a fresh demo.
- **Startup rejects an entry** — Check paths, read permissions for the non-root user, exact bytes and hashes, JSON structure, and removal of per-posting traces.
- **Render cannot detect a port** — Ensure the service uses the image command, listens on `0.0.0.0:$PORT`, and checks `/health`.
- **A report returns 404** — Confirm the selected version is in the approved manifest. If the SPA itself is absent, build frontend assets before starting the app.
