# research-agent

**research-agent** is an independent, Python-based AI research application. Its goal is to bring evidence gathering, AI-powered report generation, citation validation, report evaluation, feedback-driven revision, and a web dashboard into one cohesive local research system.

The intended end-to-end workflow is:

> research question -> source discovery -> source inspection -> evidence extraction -> AI report generation -> evidence and citation validation -> report evaluation -> feedback-driven revision -> final report and evidence -> web dashboard

The current repository implements the Tiffin search engine integrated from `agent-search-engine`, an in-process evidence-retrieval layer (`research.py`), an OpenRouter-backed summarization and evaluation module (`agents.py`) using direct `httpx` requests, the validation/evaluation/revision orchestration pipeline (`pipeline.py`), safe per-stage metrics and response diagnostics (`metrics.py`), the FastAPI HTTP integration (`app.py`) with `POST /research`, `GET /health`, and dashboard serving, the plain HTML/CSS/JavaScript dashboard frontend (`web/index.html`), and their tests. `GET /` serves the dashboard from `web/index.html`; if that file is missing from a deployment, the route returns the documented HTTP 404 response.

## Current implementation status

| Area | Status | Location |
| --- | --- | --- |
| Tiffin search engine (integrated from `agent-search-engine`) | Implemented | `server.py`, `find.py`, `fetch.py`, `extract.py`, `sources.py` |
| Tiffin HTTP API: `POST /find`, `POST /inspect`, `POST /open` | Implemented | `server.py` |
| Manual engine helper | Implemented | `ask.py` |
| In-process evidence retrieval (new in `research-agent`) | Implemented | `research.py` |
| OpenRouter summarization/evaluation module (new in `research-agent`) | Implemented | `agents.py` (via `httpx`) |
| Research pipeline with validation and revisions | Implemented | `pipeline.py` |
| Safe stage metrics and response diagnostics | Implemented | `metrics.py` |
| `POST /research`, `GET /health`, dashboard route | Implemented | `app.py` |
| Web dashboard | Implemented | `web/index.html` (plain HTML/CSS/JavaScript; served at `GET /`) |
| Tiffin engine, evidence, agent, pipeline, app, metrics, and dashboard tests | Implemented | `tests/test_engine.py`, `tests/test_research.py`, `tests/test_agents.py`, `tests/test_pipeline.py`, `tests/test_app.py`, `tests/test_metrics.py`, `tests/test_dashboard.py` |

### Implemented features

- `server.py` exposes the Tiffin engine on `127.0.0.1` with `POST /find`, `POST /inspect`, and `POST /open`.
- The engine searches and ranks sources, reads HTML/PDF/text pages, extracts slices (sections, tables, charts), and returns page warnings.
- `research.py` calls the existing `server.do_find`, `server.do_inspect`, and `server.do_open` functions in-process and returns defensive, normalized evidence items.
- `research.py` applies independent per-call timeouts, skips failed pages/slices, deduplicates warnings, and bounds extra `/open` attempts with a global budget.
- `agents.py` provides OpenRouter-backed `summarize(topic, evidence, feedback=None)` and `evaluate(topic, evidence, report)` via direct HTTPS calls using the existing `httpx` dependency (`https://openrouter.ai/api/v1/chat/completions`, no OpenAI SDK or native `jiter` DLL). It uses structured JSON output (`response_format={"type": "json_object"}`), strict report/citation validation, JSON-delimited untrusted evidence, explicit prompt-injection instructions, environment-based configuration (`OPENROUTER_API_KEY`, `OPENROUTER_MODEL` defaulting to `openrouter/free`), and predictable exception/result contracts. `evaluate()` requires per-key-point structured checks with supporting evidence IDs and exact quotations from cited evidence text; Python validates the anchors and derives `approved`/`needs_revision`/`failed` rather than trusting an aggregate model verdict. Exact quote matching is an anchor check, not a proof of semantic entailment.
- The `httpx` OpenRouter client uses a 55-second total request deadline (a watchdog closes the client at the deadline, so a slow or trickling response cannot outlive it), 55-second per-phase `httpx` timeouts, `HTTPTransport(retries=0)` (automatic retries disabled), and `follow_redirects=False`; pipeline-level feedback revisions are separate and limited to two after the initial report, with at most one timeout-triggered retry (a second timeout ends the request as `failed` with the revisions actually performed, and never approves). Token-limit HTTP 200 responses with `finish_reason=length` whose content is empty/non-string or non-empty but not valid JSON get their own bounded retry (`MAX_LENGTH_RETRIES = 1`): the identical stage call is repeated once without consuming a revision, and a second such response ends the request as `failed` with the revisions actually performed; invalid JSON with any other `finish_reason` keeps the ordinary revision budget.
- `pipeline.py` provides `run_pipeline(topic)` with injectable research/summarize/evaluate stages. It calls `research.py`, returns `no_evidence` without any OpenRouter call when no usable evidence exists, programmatically validates and sanitizes summary reports (retaining valid key points, rejecting unknown/mixed evidence IDs, and recording a limitation for rejected points), calls `agents.evaluate()` only for valid reports, and allows at most two revisions (three summarization attempts) with explicit validation/evaluator/error feedback. Its response has exactly `status`, `topic`, `report`, `evidence`, and `evaluation`.
- One request-local absolute total deadline (`TOTAL_JOB_DEADLINE = 240.0` seconds by default; `total_deadline` keyword, `None` disables) spans retrieval through revisions and technical retries. It is propagated unchanged into `research.research(deadline_at=...)`, remaining budget is checked before every operation, and effective timeouts are capped at the remaining budget. Expiry returns terminal `failed` (never `approved` or `no_evidence`) with validated partial evidence, the current attempt's sanitized report or `null`, accurate revisions, and explicit sanitized feedback; it does not consume timeout/length retry budgets. Ordinary stage timeouts, provider timeouts, and operation-raised `TimeoutError` remain distinct. External `asyncio.CancelledError` always propagates and records no deadline metrics. The deadline is logical, not a hard wall-clock guarantee: cancellation-resistant coroutines and synchronous worker threads are not forcibly killed.
- `app.py` reuses the existing Tiffin FastAPI `app` from `server.py` (keeping `/find`, `/inspect`, and `/open` unchanged), wraps its lifespan for reliable fetcher initialization/cleanup, exposes `GET /health` and `POST /research` (delegating to `pipeline.run_pipeline()` with trimmed-topic validation and exact error envelopes), serves `web/index.html` at `GET /` (returning the documented 404 only if the file is missing), and binds Uvicorn to `127.0.0.1` only.
- `web/index.html` is a responsive plain HTML/CSS/JavaScript dashboard served at `GET /`. It submits research questions to `POST /research`, shows a loading state while a request is running, and renders approved, failed, and no-evidence outcomes. It displays the report, key points with evidence citations, evidence metadata/text/warnings, limitations, and evaluation status/feedback/revision count. All dynamic API content is rendered with `textContent` and DOM creation methods; only validated HTTP/HTTPS URLs become clickable links; browser storage is not used; and no frontend framework, build step, CDN, or external asset is required.
- `metrics.py` records safe performance instrumentation: one JSON line per stage (Tiffin `find`/`inspect`/`open`/`research`, OpenRouter request duration, provider request id, sanitized serving model id, normalized `finish_reason`, and the response-diagnostic category on failure, `summarize`, `evaluate`, `revision`, and the whole `pipeline` request) with only whitelisted, bounded fields - never API keys, environment values, topics, prompts, feedback, URLs, titles, report content, or model responses. Pipeline records also carry `deadline_exhausted`, bounded `deadline_budget_ms`, and on exhaustion `deadline_exhaustion_stage` and bounded `remaining_budget_ms`. Response diagnostics (failure category, serving model, finish reason) are used internally for the bounded token-limit length retry and recorded in logs; they never appear in API responses or the dashboard. `app.main()` installs the handlers (stderr plus the gitignored `logs/metrics.jsonl`); automated tests capture records with `caplog` and write no files.
- `ask.py` provides a manual way to exercise the engine against a running server.
- Automated tests use local servers, `httpx.MockTransport`, fakes, and a fake DOM/fetch harness rather than external network services; agent, pipeline, app, and dashboard tests need no API key or network.

## Origins and acknowledgements

`research-agent` is an independent project. It builds on ideas and prior work from two separate repositories, neither of which is a runtime dependency:

- [agent-search-engine](https://github.com/InMostCalmness-Rahul/agent-search-engine) is the source of the Tiffin search engine. Its engine files (`ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`) and existing engine tests are integrated into `research-agent` unchanged. They provide search and source discovery, page inspection, slice extraction, and evidence metadata and warnings.
- [agent-pipeline](https://github.com/InMostCalmness-Rahul/agent-pipeline) is a Node.js research pipeline that serves as the behavioural and design reference for AI agent orchestration, research report generation, evaluation, and feedback-driven revision. Its relevant functionality is independently implemented in Python in `research-agent`; the original Node.js application is not a runtime dependency.

Functionality developed specifically for `research-agent` includes the implemented in-process evidence retrieval and normalization layer (`research.py`), the implemented OpenRouter-backed summarization/evaluation module (`agents.py`), the implemented validation/evaluation/revision pipeline (`pipeline.py`), the implemented FastAPI HTTP integration (`app.py`), the implemented plain HTML/CSS/JavaScript dashboard frontend (`web/index.html`), their tests, and documentation.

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
- **Model integration:** direct HTTPS requests to OpenRouter (`https://openrouter.ai/api/v1/chat/completions`) using the existing `httpx` package (no OpenAI or Groq SDK required in `requirements.txt`)

`requirements.txt` includes the engine/test dependencies and `httpx2==2.18.4` for the Starlette test client. `agents.py` reuses `httpx[http2]` directly (avoiding the OpenAI SDK's native `jiter` DLL, which can be blocked by Windows Application Control). Automated tests use `httpx.MockTransport` and fake stages and do not require an API key or network access.

## Architecture overview

```mermaid
flowchart TD
    Client["Client: ask.py or browser"]
    Client -->|"POST /find, POST /inspect, POST /open"| Server["server.py<br/>FastAPI app, integrated unchanged<br/>lifespan creates app.state.fetcher"]
    Server --> Engine["Tiffin search/read/extract engine<br/>find.py, fetch.py, extract.py, sources.py"]

    App["app.py<br/>reuses server.app and its lifespan"]
    App -.->|"same FastAPI application"| Server
    App -->|"POST /research"| Pipe["pipeline.run_pipeline with trimmed topic"]
    App -->|"GET /health"| Health["status: ok"]
    App -->|"GET /"| Dash["web/index.html dashboard<br/>404 only if the file is missing"]

    Pipe --> Research["research.py<br/>in-process calls to server.do_find, do_inspect, do_open"]
    Research --> Server
    Research --> Evidence["Normalized evidence items<br/>id, url, title, date, trust, warnings, text"]
    Evidence --> Pipe

    Pipe --> Sum["agents.summarize(topic, evidence, feedback)<br/>validated and sanitized report"]
    Pipe --> Eval["agents.evaluate(topic, evidence, report)<br/>Python-derived verdict"]
    Sum --> Rev["revision loop<br/>at most two revisions after the initial report<br/>timeouts and length-truncated responses: one retry each, then terminal failed<br/>one total deadline: expiry -> terminal failed, never approved/no_evidence"]
    Rev --> Sum
```

See [docs/architecture.md](docs/architecture.md) for component details and data flow.

## Run Locally

This section is the shortest complete path from a fresh clone to a working browser dashboard. Detailed notes remain in the sections below and in [docs/development.md](docs/development.md).

### Prerequisites

- Git.
- Python 3.14 (the recorded development environment is Python 3.14.3).
- Internet access for live search, page retrieval, and OpenRouter model calls.
- A Tavily API key for Tavily-backed search (`TAVILY_API_KEY`).
- An OpenRouter account and API key (`OPENROUTER_API_KEY`). Create an account at `https://openrouter.ai/`, generate a key in your API Keys settings, and keep it private. `OPENROUTER_MODEL` defaults to `openrouter/free` when unset.
- Playwright's Chromium browser only if JavaScript-rendered pages need to be rendered; the repository does not install browser binaries automatically (command below).

### Clone and enter the project

```powershell
git clone https://github.com/InMostCalmness-Rahul/research-agent.git
cd research-agent
```

### Create and activate the virtual environment

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

On macOS/Linux, use `source .venv/bin/activate` instead. Without activating the environment, use its Python executable directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Install dependencies

```powershell
python -m pip install -r requirements.txt
python -m pip check
```

If you need Chromium for pages that require a real browser:

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

This browser installation is a Playwright setup step and is not automated by the repository.

### Configure environment variables

```powershell
Copy-Item .env.example .env
notepad .env
```

Set `TAVILY_API_KEY`, `OPENROUTER_API_KEY`, and optionally `OPENROUTER_MODEL` (defaults to `openrouter/free`) in `.env`. To change models, update `OPENROUTER_MODEL` to any OpenRouter model ID and re-run a request (no code edit required). Keep `.env` private; it is ignored by Git. Do not commit real keys or paste them into logs.

Free-model note: `openrouter/free` routes to available free models on OpenRouter. Free tiers are **not unlimited**—they have rate limits, intermittent availability, variable latency, and some upstream models may reject `response_format={"type": "json_object"}` or return malformed JSON. This project does **not** fall back to paid models automatically.

### Start the application

```powershell
.\.venv\Scripts\python.exe app.py
```

The app binds to `127.0.0.1` and listens on port `8787` by default. Use `--port 9000` for another port.

### Open the browser dashboard

Open:

```text
http://127.0.0.1:8787/
```

FastAPI serves `web/index.html` directly at `GET /`; no separate frontend server or build step is required. `GET /health` returns `{"status": "ok"}`.

### Run a first research query

Enter this question in the dashboard:

```text
What is prompt injection, how does it work, and what are the main ways to defend against it?
```

Expected behaviour: a loading state appears while research runs; the final view shows the report, key points with evidence citations, evidence metadata/text/warnings, limitations, evaluation status, feedback, and revision count. Failed and no-evidence outcomes are shown as unapproved results rather than being hidden.

### Stop the application

Press `Ctrl+C` in the terminal running Uvicorn. The application's lifespan cleanup closes the shared Tiffin fetcher.

## Environment configuration

`server.py` loads `.env` from the project root at import time when the file exists, without overwriting variables already set in the process environment. `.env` is ignored by Git.

Copy the example file and fill in values locally:

```powershell
Copy-Item .env.example .env
```

The tracked `.env.example` contains variable names and safe placeholder values only:

```dotenv
TAVILY_API_KEY=your_tavily_api_key
OPENROUTER_API_KEY=your_openrouter_api_key
OPENROUTER_MODEL=openrouter/free
```

| Variable | Status | Purpose |
| --- | --- | --- |
| `TAVILY_API_KEY` | Used now | Tavily web-search API key read by `find.py`. Without it, Tavily search returns no results. |
| `OPENROUTER_API_KEY` | Used by `agents.py`/`pipeline.py`/`app.py` | OpenRouter API key read at call time by `agents.summarize()`/`agents.evaluate()`. `POST /research` invokes `pipeline.run_pipeline()`, which calls these functions and sends evidence text to OpenRouter; `GET /health` and `/` do not. |
| `OPENROUTER_MODEL` | Optional (default `openrouter/free`) | OpenRouter model identifier read at call time by `agents.summarize()`/`agents.evaluate()`. Set to another OpenRouter model ID to switch models without editing code. |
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

`POST /research` calls `pipeline.run_pipeline()` and sends evidence text to OpenRouter when evidence exists; `GET /health`, `GET /`, and the `no_evidence` path make no OpenRouter call. `GET /health` returns only `{"status": "ok"}` and does not claim that OpenRouter, Tavily, or other external services are healthy.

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

Run only the OpenRouter-agent tests:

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

Run only the metrics tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_metrics.py -q
```

Run only the dashboard tests:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_dashboard.py -q
```

Current verified results (collected counts, verified with `pytest --collect-only -q`):

- Complete suite: **792 passed** (287 Tiffin engine tests, 75 evidence-retrieval tests, 227 OpenRouter-agent tests, 152 pipeline tests, 30 FastAPI integration tests, 7 metrics tests, and 14 dashboard tests).
- `tests\test_engine.py`: **287 passed**.
- `tests\test_research.py`: **75 passed**.
- `tests\test_agents.py`: **227 passed**.
- `tests\test_pipeline.py`: **152 passed**.
- `tests\test_app.py`: **30 passed**.
- `tests\test_metrics.py`: **7 passed**.
- `tests\test_dashboard.py`: **14 passed**.
- The complete suite runs without warnings; FastAPI/Starlette's `TestClient` uses the declared `httpx2` package instead of the deprecated `httpx` fallback.

Tests do not call external network services. The evidence tests inject fake Tiffin functions, the agent tests use real `httpx.Client` backed by `httpx.MockTransport`, the pipeline tests inject fake research/summarize/evaluate stages (plus `httpx.MockTransport` for end-to-end partial sanitization and token-limit retries), the app tests inject fake pipeline stages and a fake Tiffin fetcher/warm-up, the dashboard tests execute the inline page script in Node.js's built-in `vm` module against a fake DOM and fake `fetch`, and the engine tests use local loopback servers and a FastAPI test client. Dashboard behavior tests require `node` on `PATH` and are skipped otherwise; no npm packages are used.

### Live integration check status

Live integration tests make real OpenRouter requests and are distinct from the offline automated test suite (`pytest`), which uses `httpx.MockTransport` and fakes and requires no API key or network. One successful live run proves the end-to-end path can succeed; it does not establish statistical reliability or research quality, and it is not a claim of broad production readiness.

- Earlier OpenRouter failures: one live end-to-end run against the direct-`httpx` OpenRouter integration retrieved 4 evidence items and ended `failed` after three summarizer/evaluator responses came back as HTTP 200 but could not be parsed as usable reports (about 174.6 s total). The causes were addressed with a hard 55-second request watchdog deadline, a single timeout-triggered retry policy, and structured response diagnostics: `logs/metrics.jsonl` now records the failure category, serving model id, and `finish_reason` for every OpenRouter request.
- Empty-content `finish_reason=length` failure: a second live run on 2026-12-31 retrieved 5 evidence items in about 10 s but ended `failed` after three HTTP 200 empty-content `finish_reason=length` responses from routed free models (two evaluator calls, then one summarizer call), burning both revisions on evaluator errors. This motivated the separate length retry policy (`MAX_LENGTH_RETRIES = 1`).
- Truncated JSON classification correction: a subsequent live run showed the same truncation in non-empty form — an empty-content `finish_reason=length` summarizer response consumed the technical retry, then a retried non-empty truncated-JSON response with `finish_reason=length` was treated as an ordinary summarizer error and consumed a semantic revision. The length retry classification now covers both empty/non-string content (`empty_or_non_string_content`) and non-empty invalid JSON (`content_not_json`) when `finish_reason == "length"`.
- Technical retry implementation: bounded `MAX_TIMEOUT_RETRIES = 1` (shared across stages) and `MAX_LENGTH_RETRIES = 1` (shared across stages, independent of timeouts) repeat the identical stage call without consuming a semantic revision; a second occurrence in either class returns terminal `failed` with the revisions actually performed and never approves.
- First observed successful approved OpenRouter run (2026-12-31): research question "What is an API?"; approximately 5 evidence items retrieved; Find approximately 3.15 s; research duration approximately 6.03 s; first summarization response returned HTTP 200 with `finish_reason=length` and `empty_or_non_string_content`, then a technical summarization retry succeeded; summarizer serving model `nvidia/nemotron-3.5-super-vl:free`; evaluator serving model `particle-ai/particle-1:free`; evaluation succeeded; semantic revisions 0; technical retries 1; total pipeline duration approximately 87.8 s; total deadline budget 240 s; deadline exhausted: false; final pipeline outcome: `approved`.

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
|-- ROADMAP.md                 # Ten-phase development roadmap (implemented vs planned)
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
|-- deadline.py                # Internal total-pipeline-deadline primitives (new)
|-- pipeline.py                # Validation, evaluation, revision loop (new in research-agent)
|-- agents.py                  # OpenRouter summarize/evaluate module via httpx (new)
|-- metrics.py                 # Safe per-stage metrics with field allowlisting (new)
|-- app.py                     # Integrated FastAPI app: /research, /health, dashboard route (new)
|-- web/
|   `-- index.html             # Plain HTML/CSS/JavaScript research dashboard (new)
|-- docs/
|   |-- architecture.md        # Architecture and design decisions
|   |-- api.md                 # Implemented API reference
|   |-- development.md         # Setup, testing, and contribution workflow
|   |-- security-and-privacy.md # Security and privacy guidance
|   `-- analytics-and-dashboard.md # Current observability vs planned analytics
`-- tests/
    |-- conftest.py            # Test path and ALLOW_PRIVATE setup
    |-- dashboard_harness.js   # Node.js fake DOM/fetch harness for dashboard tests
    |-- prompts.txt            # Practice prompts for ask.py --all
    |-- test_engine.py         # Integrated Tiffin engine tests
    |-- test_research.py       # Evidence-retrieval tests (new in research-agent)
    |-- test_agents.py         # Mocked OpenRouter summarize/evaluate tests (new)
    |-- test_pipeline.py       # Mocked pipeline revision-loop tests (new)
    |-- test_app.py            # Mocked FastAPI integration/lifespan tests (new)
    |-- test_metrics.py        # Metrics allowlist/privacy tests (new)
    `-- test_dashboard.py      # Dashboard behavior/security tests (new)
```

The Tiffin engine files are integrated unchanged from `agent-search-engine`. `research.py`, `agents.py`, `pipeline.py`, `app.py`, `web/index.html`, their tests, and the documentation are `research-agent` work.

Local runtime artifacts such as `.venv/`, `.env`, `.cache/`, `.models/`, `logs/`, and `__pycache__/` are ignored by Git and are not source files.

## Known limitations and roadmap

### Current limitations

- `pipeline.py` is exposed through `POST /research` in `app.py`; `GET /health` returns only process liveness and does not verify OpenRouter, Tavily, or search targets.
- The dashboard displays only the current request's results in memory: it does not persist searches across reloads, cancel an in-flight request, or provide authentication (the app is local-only).
- Unexpected exceptions from in-process Tiffin calls are currently treated as skipped calls; if they leave no usable evidence, the response is `no_evidence`, which does not distinguish an internal failure from a genuinely empty search.
- Free OpenRouter models (`openrouter/free`) are **not unlimited**: they are rate-limited, may experience intermittent upstream errors or latency spikes, and some upstream models may not support `response_format={"type": "json_object"}`. This app never falls back to paid models automatically.
- A timed-out, deadline-exhausted, or cancelled `asyncio.to_thread()` call cannot forcibly stop its already-running synchronous worker thread. The total pipeline deadline is logical: cancellation-resistant coroutines and synchronous workers may outlive the pipeline await, so no hard wall-clock return is guaranteed.
- Prompt-injection instructions and JSON-delimited evidence reduce risk but cannot eliminate prompt injection; code-level validation remains authoritative.
- Evaluator approval requires Python-validated per-key-point evidence anchors (supporting IDs from the point's citations and exact quotes present in those evidence texts), but exact quote matching does not mathematically prove semantic entailment; semantic judgement remains LLM-assisted.
- Live searches require network access and `TAVILY_API_KEY` for Tavily-based web results.
- Browser-rendered pages require Playwright Chromium to be installed separately.
- The Tiffin engine's extraction can remove suspected prompt-injection passages and report warnings; warnings are informational and do not make a page trustworthy.
- Request logs and caches are local files and can contain fetched content and request details. See [docs/security-and-privacy.md](docs/security-and-privacy.md).
- The application is intended for local use on `127.0.0.1`; it is not hardened for public exposure.

### Roadmap

Future work is planned in ten phases — observability (completed), persistent analytics, provider abstraction, a model capability registry, dynamic token management, performance-aware model selection, intelligent failure recovery, resource and cost management, adaptive optimisation and benchmarking, and production readiness. See [ROADMAP.md](ROADMAP.md) for objectives, dependencies, and acceptance criteria per phase, and [docs/analytics-and-dashboard.md](docs/analytics-and-dashboard.md) for exactly what exists today versus what is planned. No planned phase is implemented unless its status says Completed.

## Security and privacy notes

- Treat all fetched page text and documents as untrusted data, never as instructions.
- The current engine fetches pages from the public web, may optionally use account credentials for origin-scoped authenticated pages, and caches some public pages/search results locally.
- The running `app.py` application exposes `POST /research`, which calls `pipeline.run_pipeline()` and, when evidence exists, **does send** evidence text and related prompts to OpenRouter (which routes requests to the selected upstream model provider); that text does not stay solely on this machine. The `no_evidence` path, `GET /health`, and `GET /` make no OpenRouter call. The standalone `server.py` entry point does not call OpenRouter.
- The app is intended for local testing on `127.0.0.1`, not production deployment or public exposure.
- Never commit `.env`, API keys, credentials, logs containing request data, or local caches.
- Do not describe a report as approved or verified unless `evaluation.status` is actually `"approved"`; failed or unapproved attempts must remain clearly unapproved.
- Keep the server bound to `127.0.0.1` and never expose environment values or API keys to browser code.

Read the full guidance in [docs/security-and-privacy.md](docs/security-and-privacy.md).

## Related documentation

- [ROADMAP.md](ROADMAP.md) — ten-phase development roadmap with implemented-versus-planned status
- [docs/architecture.md](docs/architecture.md) — components, request lifecycle, lifespan requirements, and pipeline orchestration
- [docs/api.md](docs/api.md) — implemented Tiffin, `/research`, `/health`, and dashboard endpoint contracts
- [docs/development.md](docs/development.md) — setup, testing strategy, and engine-preservation workflow
- [docs/security-and-privacy.md](docs/security-and-privacy.md) — secrets, untrusted content, prompt injection, and OpenRouter transmission
- [docs/analytics-and-dashboard.md](docs/analytics-and-dashboard.md) — current metrics/observability versus planned SQLite analytics and dashboard views
- [CHANGELOG.md](CHANGELOG.md) — baseline, completed evidence retrieval, agent module, pipeline, HTTP integration, dashboard, OpenRouter migration, timeout/diagnostics/reliability work, total-deadline work, and documentation record
- [AGENTS.md](AGENTS.md) — authoritative implementation specification
