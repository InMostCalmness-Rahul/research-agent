# research-agent

**research-agent** is an independent, Python-based AI research application. Its goal is to bring evidence gathering, AI-powered report generation, citation validation, report evaluation, feedback-driven revision, and a web dashboard into one cohesive local research system.

The intended end-to-end workflow is:

> research question -> source discovery -> source inspection -> evidence extraction -> AI report generation -> evidence and citation validation -> report evaluation -> feedback-driven revision -> final report and evidence -> web dashboard

The current repository implements the Tiffin search engine integrated from `agent-search-engine`, an in-process evidence-retrieval layer (`research.py`), a Groq-backed summarization and evaluation module (`agents.py`), the validation/evaluation/revision orchestration pipeline (`pipeline.py`), the FastAPI HTTP integration (`app.py`) with `POST /research`, `GET /health`, and dashboard serving, the plain HTML/CSS/JavaScript dashboard frontend (`web/index.html`), and their tests. `GET /` serves the dashboard from `web/index.html`; if that file is missing from a deployment, the route returns the documented HTTP 404 response.

## Current implementation status

| Area | Status | Location |
| --- | --- | --- |
| Tiffin search engine (integrated from `agent-search-engine`) | Implemented | `server.py`, `find.py`, `fetch.py`, `extract.py`, `sources.py` |
| Tiffin HTTP API: `POST /find`, `POST /inspect`, `POST /open` | Implemented | `server.py` |
| Manual engine helper | Implemented | `ask.py` |
| In-process evidence retrieval (new in `research-agent`) | Implemented | `research.py` |
| Groq summarization/evaluation module (new in `research-agent`) | Implemented | `agents.py` |
| Tiffin engine, evidence, agent, pipeline, app, and dashboard tests | Implemented | `tests/test_engine.py`, `tests/test_research.py`, `tests/test_agents.py`, `tests/test_pipeline.py`, `tests/test_app.py`, `tests/test_dashboard.py` |
| Research pipeline with validation and revisions | Implemented | `pipeline.py` |
| `POST /research`, `GET /health`, dashboard route | Implemented | `app.py` |
| Web dashboard | Implemented | `web/index.html` (plain HTML/CSS/JavaScript; served at `GET /`) |

### Implemented features

- `server.py` exposes the Tiffin engine on `127.0.0.1` with `POST /find`, `POST /inspect`, and `POST /open`.
- The engine searches and ranks sources, reads HTML/PDF/text pages, extracts slices (sections, tables, charts), and returns page warnings.
- `research.py` calls the existing `server.do_find`, `server.do_inspect`, and `server.do_open` functions in-process and returns defensive, normalized evidence items.
- `research.py` applies independent per-call timeouts, skips failed pages/slices, deduplicates warnings, and bounds extra `/open` attempts with a global budget.
- `agents.py` provides Groq-backed `summarize(topic, evidence, feedback=None)` and `evaluate(topic, evidence, report)` with structured JSON output, strict report/citation validation, JSON-delimited untrusted evidence, explicit prompt-injection instructions, environment-based configuration (`GROQ_API_KEY`, `GROQ_MODEL`), and predictable exception/result contracts. `evaluate()` requires per-key-point structured checks with supporting evidence IDs and exact quotations from cited evidence text; Python validates the anchors and derives `approved`/`needs_revision`/`failed` rather than trusting an aggregate model verdict. Exact quote matching is an anchor check, not a proof of semantic entailment.
- The Groq SDK client uses a 55-second request timeout and `max_retries=0`; pipeline-level feedback revisions are separate and limited to two after the initial report.
- `pipeline.py` provides `run_pipeline(topic)` with injectable research/summarize/evaluate stages. It calls `research.py`, returns `no_evidence` without any Groq call when no usable evidence exists, programmatically validates and sanitizes summary reports (retaining valid key points, rejecting unknown/mixed evidence IDs, and recording a limitation for rejected points), calls `agents.evaluate()` only for valid reports, and allows at most two revisions (three summarization attempts) with explicit validation/evaluator/error feedback. Its response has exactly `status`, `topic`, `report`, `evidence`, and `evaluation`.
- `app.py` reuses the existing Tiffin FastAPI `app` from `server.py` (keeping `/find`, `/inspect`, and `/open` unchanged), wraps its lifespan for reliable fetcher initialization/cleanup, exposes `GET /health` and `POST /research` (delegating to `pipeline.run_pipeline()` with trimmed-topic validation and exact error envelopes), serves `web/index.html` at `GET /` (returning the documented 404 only if the file is missing), and binds Uvicorn to `127.0.0.1` only.
- `web/index.html` is a responsive plain HTML/CSS/JavaScript dashboard served at `GET /`. It submits research questions to `POST /research`, shows a loading state while a request is running, and renders approved, failed, and no-evidence outcomes. It displays the report, key points with evidence citations, evidence metadata/text/warnings, limitations, and evaluation status/feedback/revision count. All dynamic API content is rendered with `textContent` and DOM creation methods; only validated HTTP/HTTPS URLs become clickable links; browser storage is not used; and no frontend framework, build step, CDN, or external asset is required.
- `ask.py` provides a manual way to exercise the engine against a running server.
- Automated tests use local servers, fakes, and a fake DOM/fetch harness rather than external network services; agent, pipeline, app, and dashboard tests inject fake Groq clients/stages or fake fetch responses and need no API key or network.

## Origins and acknowledgements

`research-agent` is an independent project. It builds on ideas and prior work from two separate repositories, neither of which is a runtime dependency:

- [agent-search-engine](https://github.com/InMostCalmness-Rahul/agent-search-engine) is the source of the Tiffin search engine. Its engine files (`ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`) and existing engine tests are integrated into `research-agent` unchanged. They provide search and source discovery, page inspection, slice extraction, and evidence metadata and warnings.
- [agent-pipeline](https://github.com/InMostCalmness-Rahul/agent-pipeline) is a Node.js research pipeline that serves as the behavioural and design reference for AI agent orchestration, research report generation, evaluation, and feedback-driven revision. Its relevant functionality is independently implemented in Python in `research-agent`; the original Node.js application is not a runtime dependency.

Functionality developed specifically for `research-agent` includes the implemented in-process evidence retrieval and normalization layer (`research.py`), the implemented Groq-backed summarization/evaluation module (`agents.py`), the implemented validation/evaluation/revision pipeline (`pipeline.py`), the implemented FastAPI HTTP integration (`app.py`), the implemented plain HTML/CSS/JavaScript dashboard frontend (`web/index.html`), their tests, and documentation.

`research-agent` is a standalone application: neither original repository is needed to understand, install, or run it. It is not presented as an officially affiliated product of those repositories.

Repository links above were verified from the original repositories' Git remotes.

Attribution is not a license grant. No licensing permissions are asserted here, and no license has been added for upstream material. Check the redistribution terms of both original repositories before public distribution; check applicable terms before uploading this repository to private third-party hosting as well.

## Technology stack

- **Runtime:** Python 3.14 (the project virtual environment currently uses Python 3.14.3)
- **HTTP server:** FastAPI and Uvicorn
- **HTTP client:** `httpx[http2]`
- **HTML/PDF extraction:** `selectolax`, `pdfplumber`, `python-dateutil`
- **Ranking/search:** `bm25s`, `flashrank` (with ONNX Runtime used by `find.py`)
- **Browser rendering:** `playwright` with Chromium for JavaScript-dependent pages
- **Tokenization:** `tokenizers<0.23`
- **Testing:** `pytest`; FastAPI/Starlette's `TestClient` uses `httpx2` (`httpx2==2.18.4` declared in `requirements.txt`); dashboard behavior tests also use Node.js's built-in `vm` module with no npm packages
- **Model integration:** the `groq` Python package (`groq==1.7.0` is declared in `requirements.txt`)

`requirements.txt` includes the engine/test dependencies, `httpx2==2.18.4` for the Starlette test client, and `groq==1.7.0`. The existing local `.venv` was verified with Groq 1.7.0 installed and `pip check` clean. A fresh clone does not include that virtual environment; install `requirements.txt` before running the application. Automated tests use fake Groq clients and do not require an API key or network access.

## Architecture overview

```text
Client / ask.py
      |
      v
FastAPI server (server.py)  -->  Tiffin search/read/extract engine
  POST /find                      find.py, fetch.py, extract.py, sources.py
  POST /inspect
  POST /open

research.py  -- in-process calls -->  server.do_find / do_inspect / do_open
      |
      v
Normalized evidence items: id, url, title, date, trust, warnings, text

pipeline.py (implemented)
  research.py --> defensive evidence
  agents.summarize(topic, evidence, feedback=None)  -->  validated/sanitized report
  agents.evaluate(topic, evidence, report)  -->  Python-derived verdict
  revision loop: at most two revisions after the initial report

app.py (implemented; reuses server.app and its lifespan)
  POST /research --> pipeline.run_pipeline(trimmed topic)
  GET /health    --> {"status": "ok"}
  GET /          --> web/index.html (implemented dashboard; 404 only if file missing)
```

See [docs/architecture.md](docs/architecture.md) for component details and data flow.

## Prerequisites

- Python 3.14 (the recorded development environment is Python 3.14.3).
- Internet access when running live searches and fetching pages.
- A Tavily API key for Tavily web search (`TAVILY_API_KEY`).
- Playwright's Chromium browser if JavaScript-rendered pages need to be rendered. The repository does not install browser binaries automatically.
- For `agents.py` and `pipeline.py` report generation/evaluation: a Groq API key and model name (`GROQ_API_KEY`, `GROQ_MODEL`) plus the `groq` package. Automated tests do not need them.

## Installation and virtual environment setup

Run commands from the project root.

Create and activate a virtual environment if one does not already exist:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip check
Copy-Item .env.example .env
notepad .env
```

Replace the key placeholders in `.env` with your own values; do not commit that file. `TAVILY_API_KEY` enables Tavily-backed searches. `GROQ_API_KEY` and `GROQ_MODEL` are required for live report generation and evaluation. The existing local `.venv` already has Groq 1.7.0; new environments receive it from `requirements.txt`.

On macOS/Linux, use the corresponding activation command:

```bash
source .venv/bin/activate
```

Install the Python dependencies:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If you need Chromium for pages that require a real browser:

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

This browser installation command is a Playwright setup step and is not automated by the repository.

## Environment configuration

`server.py` loads `.env` from the project root at import time when the file exists, without overwriting variables already set in the process environment. `.env` is ignored by Git.

Copy the example file and fill in values locally:

```powershell
Copy-Item .env.example .env
```

The tracked `.env.example` contains variable names and safe placeholder values only:

```dotenv
TAVILY_API_KEY=your_tavily_api_key
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=your_groq_model
```

| Variable | Status | Purpose |
| --- | --- | --- |
| `TAVILY_API_KEY` | Used now | Tavily web-search API key read by `find.py`. Without it, Tavily search returns no results. |
| `GROQ_API_KEY` | Used by `agents.py`/`pipeline.py`/`app.py` | Groq API key read at call time by `agents.summarize()`/`agents.evaluate()`. `POST /research` invokes `pipeline.run_pipeline()`, which calls these functions and sends evidence text to Groq; `GET /health` and `/` do not. |
| `GROQ_MODEL` | Used by `agents.py`/`pipeline.py`/`app.py` | Groq model identifier read at call time by `agents.summarize()`/`agents.evaluate()`. |
| `ALLOW_PRIVATE` | Tests/debug only | When set to `1`, `fetch.py` permits non-global/private IP addresses. Tests set this in `tests/conftest.py`; do not enable it for normal use. |
| `DEBUG` | Optional | When set, `server.py` re-raises unexpected handler exceptions instead of only returning the generic internal error. |

Never commit `.env`, API keys, or credentials. See [docs/security-and-privacy.md](docs/security-and-privacy.md).

## Running the application

`app.py` is the integrated application entry point. It reuses the Tiffin FastAPI `app` from `server.py`, enters the Tiffin lifespan so the shared fetcher is initialized and cleaned up, adds `POST /research`, `GET /health`, and `GET /` (serving the implemented dashboard from `web/index.html`, or the documented 404 if the file is missing), and binds to `127.0.0.1` only. It listens on port `8787` by default:

```powershell
.\.venv\Scripts\python.exe app.py
```

To choose another port:

```powershell
.\.venv\Scripts\python.exe app.py --port 9000
```

`POST /research` calls `pipeline.run_pipeline()` and sends evidence text to Groq when evidence exists; `GET /health`, `GET /`, and the `no_evidence` path make no Groq call. `GET /health` returns only `{"status": "ok"}` and does not claim that Groq, Tavily, or other external services are healthy.

`server.py` remains available as the standalone Tiffin engine server (`python server.py`). It binds to `127.0.0.1` and exposes only `/find`, `/inspect`, and `/open`; it does not serve a dashboard or expose `/research` or `/health`.

With the server running, the helper script `ask.py` can exercise the engine. It assumes the server is on the default port `8787`:

```powershell
# Find results, inspect the first result, and open its first slice
.\.venv\Scripts\python.exe ask.py "your research question"

# Run one prompt from tests/prompts.txt
.\.venv\Scripts\python.exe ask.py --all A1-07

# Show which outline slices match a regular expression
.\.venv\Scripts\python.exe ask.py --rank "https://example.org/page" "query" "term"
```

Available endpoints and full request/response examples are documented in [docs/api.md](docs/api.md).

## Running tests

Run the complete suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Run only the evidence-retrieval tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_research.py -q
```

Run only the Groq-agent tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_agents.py -q
```

Run only the pipeline tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_pipeline.py -q
```

Run only the FastAPI integration tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_app.py -q
```

Run only the dashboard tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_dashboard.py -q
```

Current verified results:

- Complete suite: **629 passed** (287 Tiffin engine tests, 62 evidence-retrieval tests, 158 Groq-agent tests, 78 pipeline tests, 30 FastAPI integration tests, and 14 dashboard tests).
- `tests\test_research.py`: **62 passed**.
- `tests\test_agents.py`: **158 passed**.
- `tests\test_pipeline.py`: **78 passed**.
- `tests\test_app.py`: **30 passed**.
- `tests\test_dashboard.py`: **14 passed**.
- The complete suite runs without warnings; FastAPI/Starlette's `TestClient` uses the declared `httpx2` package instead of the deprecated `httpx` fallback.

Tests do not call external network services. The evidence tests inject fake Tiffin functions, the agent tests inject fake Groq clients/replies, the pipeline tests inject fake research/summarize/evaluate stages, the app tests inject fake pipeline stages and a fake Tiffin fetcher/warm-up, the dashboard tests execute the inline page script in Node.js's built-in `vm` module against a fake DOM and fake `fetch`, and the engine tests use local loopback servers and a FastAPI test client. Dashboard behavior tests require `node` on `PATH` and are skipped otherwise; no npm packages are used.

### Live integration check (Step 6E)

One local integration check successfully called `GET /health`, loaded the dashboard with `GET /`, verified the invalid-request HTTP 400 contract, and made one live `POST /research` request for “What is the Python Enhancement Proposal PEP 8?”. The response was approved, but Tiffin supplied only one evidence passage of 35 characters; the report limited its claim accordingly. This confirms that the local integration path worked for that request only. It is not a benchmark of retrieval coverage, answer quality across topics, or production readiness. No API key is included in this documentation.

## API endpoints

Base URL for the default server: `http://127.0.0.1:8787`.

| Endpoint | Status | Request body | Success reply |
| --- | --- | --- | --- |
| `POST /find` | Implemented | `{"query": "...", ...}` | `{"results": [{"url", "title", "date", "trust", "why"}]}` |
| `POST /inspect` | Implemented | `{"url": "...", "query": "..."}` | `{"outline": [{"slice_id", "kind", "title", "tokens"}], "warnings": [...]}` |
| `POST /open` | Implemented | `{"url": "...", "slice_id": "..."}` | `{"slice_id", "kind", "content", "date", "warnings"}` |
| `POST /research` | Implemented | `{"topic": "..."}` | Pipeline response with exactly `status`, `topic`, `report`, `evidence`, `evaluation` |
| `GET /health` | Implemented | None | `{"status": "ok"}` |
| `GET /` | Implemented | None | `web/index.html` dashboard (`text/html`); HTTP 404 `not_found` only if the file is missing |

The Tiffin endpoints (`/find`, `/inspect`, `/open`) return handled errors as HTTP 200 with an error envelope:

```json
{
  "error": {
    "code": "unsupported",
    "message": "'query' must be a non-empty string."
  }
}
```

Tiffin error codes are `unsupported`, `blocked`, `not_found` (`/open` only), and `internal` (including timeouts). `POST /research` returns HTTP 400 with `{"error": {"code": "invalid_request", "message": "'topic' must be a non-empty string."}}` for invalid topics, and HTTP 500 with a generic safe `internal` envelope for unexpected pipeline exceptions. See [docs/api.md](docs/api.md) for validation rules, timeouts, response shapes, and examples.

Quick example against a running server:

```powershell
$body = @{ query = "example research question" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8787/find" -ContentType "application/json" -Body $body
```

## Project directory structure

```text
research-agent/
|-- AGENTS.md                  # Authoritative implementation specification
|-- README.md                  # Project overview (this file)
|-- CHANGELOG.md               # Project baseline and change record
|-- requirements.txt           # Current engine/test dependencies
|-- .env.example               # Example environment placeholders
|-- .gitignore                 # Ignores .env, venv, caches, logs, models
|-- ask.py                     # Tiffin manual helper (integrated unchanged)
|-- server.py                  # Tiffin FastAPI app and endpoints (integrated unchanged)
|-- find.py                    # Tiffin search, ranking, and findings (integrated unchanged)
|-- fetch.py                   # Tiffin fetching and account handling (integrated unchanged)
|-- extract.py                 # Tiffin HTML/PDF/text extraction (integrated unchanged)
|-- sources.py                 # Tiffin primary-source connectors (integrated unchanged)
|-- research.py                # In-process evidence retrieval (new in research-agent)
|-- pipeline.py                # Validation, evaluation, revision loop (new in research-agent)
|-- agents.py                  # Groq summarize/evaluate module (new in research-agent)
|-- app.py                     # Integrated FastAPI app: /research, /health, dashboard route (new)
|-- web/
|   `-- index.html             # Plain HTML/CSS/JavaScript research dashboard (new)
|-- docs/
|   |-- architecture.md        # Architecture and design decisions
|   |-- api.md                 # Implemented API reference
|   |-- development.md         # Setup, testing, and contribution workflow
|   `-- security-and-privacy.md # Security and privacy guidance
`-- tests/
    |-- conftest.py            # Test path and ALLOW_PRIVATE setup
    |-- dashboard_harness.js   # Node.js fake DOM/fetch harness for dashboard tests
    |-- prompts.txt            # Practice prompts for ask.py --all
    |-- test_engine.py         # Integrated Tiffin engine tests
    |-- test_research.py       # Evidence-retrieval tests (new in research-agent)
    |-- test_agents.py         # Mocked Groq summarize/evaluate tests (new)
    |-- test_pipeline.py       # Mocked pipeline revision-loop tests (new)
    |-- test_app.py            # Mocked FastAPI integration/lifespan tests (new)
    `-- test_dashboard.py      # Dashboard behavior/security tests (new)
```

The Tiffin engine files are integrated unchanged from `agent-search-engine`. `research.py`, `agents.py`, `pipeline.py`, `app.py`, `web/index.html`, their tests, and the documentation are `research-agent` work.

Local runtime artifacts such as `.venv/`, `.env`, `.cache/`, `.models/`, `logs/`, and `__pycache__/` are ignored by Git and are not source files.

## Known limitations and roadmap

### Current limitations

- `pipeline.py` is exposed through `POST /research` in `app.py`; `GET /health` returns only process liveness and does not verify Groq, Tavily, or search targets.
- The dashboard displays only the current request's results in memory: it does not persist searches across reloads, cancel an in-flight request, or provide authentication (the app is local-only).
- Unexpected exceptions from in-process Tiffin calls are currently treated as skipped calls; if they leave no usable evidence, the response is `no_evidence`, which does not distinguish an internal failure from a genuinely empty search.
- The Step 6E PEP 8 check received one 35-character passage and returned a narrow, approved report. Sparse evidence can therefore produce an approved but limited result; approval is not a guarantee of comprehensiveness or independent corroboration.
- A timed-out or cancelled `asyncio.to_thread()` call cannot forcibly stop its already-running synchronous worker thread.
- The existing `.venv` has Groq 1.7.0 installed. Fresh environments should install it from `requirements.txt`; tests use fakes.
- Prompt-injection instructions and JSON-delimited evidence reduce risk but cannot eliminate prompt injection; code-level validation remains authoritative.
- Evaluator approval requires Python-validated per-key-point evidence anchors (supporting IDs from the point's citations and exact quotes present in those evidence texts), but exact quote matching does not mathematically prove semantic entailment; semantic judgement remains LLM-assisted.
- Live searches require network access and `TAVILY_API_KEY` for Tavily-based web results.
- Browser-rendered pages require Playwright Chromium to be installed separately.
- The Tiffin engine's extraction can remove suspected prompt-injection passages and report warnings; warnings are informational and do not make a page trustworthy.
- Request logs and caches are local files and can contain fetched content and request details. See [docs/security-and-privacy.md](docs/security-and-privacy.md).
- The application is intended for local use on `127.0.0.1`; it is not hardened for public exposure.

## Security and privacy notes

- Treat all fetched page text and documents as untrusted data, never as instructions.
- The current engine fetches pages from the public web, may optionally use account credentials for origin-scoped authenticated pages, and caches some public pages/search results locally.
- The running `app.py` application exposes `POST /research`, which calls `pipeline.run_pipeline()` and, when evidence exists, **does send** evidence text and related prompts to Groq; that text does not stay solely on this machine. The `no_evidence` path, `GET /health`, and `GET /` make no Groq call. The standalone `server.py` entry point does not call Groq.
- The app is intended for local testing on `127.0.0.1`, not production deployment or public exposure.
- Never commit `.env`, API keys, credentials, logs containing request data, or local caches.
- Do not describe a report as approved or verified unless `evaluation.status` is actually `"approved"`; failed or unapproved attempts must remain clearly unapproved.
- Keep the server bound to `127.0.0.1` and never expose environment values or API keys to browser code.

Read the full guidance in [docs/security-and-privacy.md](docs/security-and-privacy.md).

## Related documentation

- [docs/architecture.md](docs/architecture.md) — components, evidence flow, lifespan requirements, and pipeline orchestration
- [docs/api.md](docs/api.md) — implemented Tiffin, `/research`, and `/health` endpoint contracts
- [docs/development.md](docs/development.md) — setup, testing strategy, and engine-preservation workflow
- [docs/security-and-privacy.md](docs/security-and-privacy.md) — secrets, untrusted content, prompt injection, and Groq transmission
- [CHANGELOG.md](CHANGELOG.md) — baseline, completed evidence retrieval, Groq agent module, pipeline, HTTP integration, and dashboard record
- [AGENTS.md](AGENTS.md) — authoritative implementation specification
