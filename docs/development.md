# Development Guide

## Development environment

`research-agent` is an independent, flat Python application rooted in this repository. The target runtime is Python 3.14; the existing `.venv` was recorded as Python 3.14.3. Check the active interpreter with:

```powershell
.\.venv\Scripts\python.exe --version
```

`install` instructions below assume commands are run from the repository root.

## Dependency installation

Create a virtual environment only if `.venv` does not already exist:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install the declared dependencies and check the environment:

```powershell
python -m pip install -r requirements.txt
python -m pip check
```

On macOS/Linux, use `.venv/bin/python` instead of `.venv\Scripts\python.exe`.

Current direct dependencies in `requirements.txt`:

- `fastapi`
- `uvicorn`
- `httpx[http2]`
- `httpx2==2.18.4`
- `selectolax`
- `bm25s`
- `flashrank`
- `tokenizers<0.23`
- `pdfplumber`
- `playwright`
- `python-dateutil`
- `groq==1.7.0`
- `pytest`

`httpx2==2.18.4` is declared for FastAPI/Starlette's `TestClient`, avoiding its deprecated `httpx` fallback. `groq==1.7.0` is declared for `agents.py` and is installed in the existing local `.venv` (verified during Step 6E). A new environment gets Groq from `requirements.txt`. The Groq SDK request timeout is 55 seconds with `max_retries=0`; pipeline orchestration owns the separate 60-second stage waits and at most two revisions after the initial report. Do not change the Python version or downgrade/upgrade existing packages as part of adding dependencies. Automated tests use fake Groq clients and do not need an API key or network access.

For pages that need JavaScript rendering, Playwright also needs a browser binary:

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

This browser installation is separate from `pip install` and is not automated by the repository.

The ranking model used by `find.py` is loaded through FlashRank with a local cache under `.models/` and may be downloaded on first use. `.models/` is ignored by Git.

## Environment configuration

Copy `.env.example` to `.env` for local development and replace placeholders with your own values:

```powershell
Copy-Item .env.example .env
notepad .env
```

`server.py` loads `.env` at import time using `os.environ.setdefault`, so already-set process environment variables take precedence. `.env` is ignored by Git.

`.env.example` contains safe placeholders only. Supply your own `TAVILY_API_KEY` for Tavily-backed search and `GROQ_API_KEY` plus `GROQ_MODEL` for live summarization/evaluation. Do not copy real values into the example file or print them in logs.

| Variable | Current use |
| --- | --- |
| `TAVILY_API_KEY` | Read by `find.py` for Tavily web search. If absent, Tavily requests return no results. |
| `GROQ_API_KEY` | Read at call time by `agents.summarize()`/`agents.evaluate()`, which `pipeline.run_pipeline()` orchestrates. `POST /research` invokes the pipeline; `GET /health` and `/` do not. Tests use fake clients/stages. |
| `GROQ_MODEL` | Read at call time by `agents.summarize()`/`agents.evaluate()`. Tests use fake clients. |
| `ALLOW_PRIVATE` | Read by `fetch.py`; `tests/conftest.py` sets it to `1` for local tests. It permits private/non-global IP addresses and must not be enabled for normal use. |
| `DEBUG` | Checked by `server.py`; when enabled, unexpected handler exceptions are re-raised. |

Never commit `.env`, API keys, credentials, authorization headers, or logs that may contain private data. Never print environment values from endpoints or browser code.

## Running the app during development

Start the integrated application, which reuses the Tiffin FastAPI app and exposes `POST /research`, `GET /health`, and `GET /`:

```powershell
.\.venv\Scripts\python.exe app.py
```

Use another port if needed:

```powershell
.\.venv\Scripts\python.exe app.py --port 9000
```

`app.py` binds Uvicorn to `127.0.0.1` only. `POST /research` calls `pipeline.run_pipeline()` and sends evidence text to Groq when evidence exists; configure `GROQ_API_KEY` and `GROQ_MODEL` before making live model calls. Open `http://127.0.0.1:8787/` in a browser to use the implemented dashboard from `web/index.html`; it requires no build step or external assets. The dashboard sends the entered topic to `POST /research` and displays approved, failed, or no-evidence results without storing them in browser storage. `GET /` returns the documented HTTP 404 only if `web/index.html` is missing. This project is intended for local testing, not production deployment.

The standalone Tiffin engine server remains available:

```powershell
.\.venv\Scripts\python.exe server.py
```

The helper assumes the default `127.0.0.1:8787` address:

```powershell
.\.venv\Scripts\python.exe ask.py "query" [role]
.\.venv\Scripts\python.exe ask.py --all [task]
.\.venv\Scripts\python.exe ask.py --rank URL "query" "regex"
```

## Test commands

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

Collect test names without running:

```powershell
.\.venv\Scripts\python.exe -m pytest --collect-only -q
```

The dashboard behavior tests execute the inline script from `web/index.html` with Node.js's built-in `vm` module and a fake DOM/fetch harness (`tests/dashboard_harness.js`). They require `node` on `PATH` and are skipped if Node.js is unavailable. No npm install or extra package is needed.

Current verified counts:

- Complete suite: **629 passed**.
- Collected tests: 629 total, consisting of 287 integrated Tiffin engine tests, 62 `research-agent` evidence-retrieval tests, 158 Groq-agent tests, 78 pipeline tests, 30 FastAPI integration tests, and 14 dashboard tests.
- `tests/test_research.py`: 62 passed.
- `tests/test_agents.py`: 158 passed.
- `tests/test_pipeline.py`: 78 passed.
- `tests/test_app.py`: 30 passed.
- `tests/test_dashboard.py`: 14 passed.

The complete suite runs without warnings. FastAPI/Starlette's `TestClient` uses the declared and installed `httpx2` package instead of the deprecated `httpx` fallback.

### Live integration check (Step 6E)

One live local check successfully exercised `GET /health`, `GET /` (dashboard), the invalid-request HTTP 400 contract, and exactly one `POST /research` request for “What is the Python Enhancement Proposal PEP 8?”. It returned an approved report, but retrieval produced only one 35-character evidence passage; the report made a correspondingly narrow claim. This verifies that one end-to-end request completed, not broad retrieval quality or production readiness. No further live Groq request was made during the final audit.

## Testing strategy

### Tiffin engine tests (`tests/test_engine.py`)

- Exercise the integrated Tiffin engine through FastAPI's `TestClient` and local loopback HTTP servers.
- Test extraction, prompt-injection handling, rendering, accounts, origin restrictions, source lookups, ranking, and endpoint contracts.
- Use `tests/conftest.py` to add the project root to `sys.path` and set `ALLOW_PRIVATE=1` for local loopback tests only.
- Must continue passing unchanged. They cover the baseline engine behavior that new work must not break.

### Evidence-retrieval tests (`tests/test_research.py`)

- Use fake asynchronous `find_fn`, `inspect_fn`, and `open_fn` functions; no real Tiffin calls or network.
- An autouse fixture patches `fetch.Fetcher.get` and `server.do_find`/`do_inspect`/`do_open` to raise if an accidental real engine call occurs.
- Cover successful multi-page flow, documented request fields, date fallback and warning deduplication, malformed replies, raised `Fail`/`Blocked`/timeouts, missing/duplicate slices, page/outline ordering, deterministic IDs, lifespan usage, and timeout configuration.
- Cover the corrected `/open` budget: every extra attempt counts even when the call fails or times out, while the first valid slice of each inspected page is still attempted.

### Groq-agent tests (`tests/test_agents.py`)

- Use fake Groq clients/replies and a fake environment key/model; no real SDK client, API key, or network call.
- An autouse fixture replaces the SDK factory with a guard that fails on accidental real client creation.
- Cover summarizer valid reports, field stripping, missing/empty/invalid fields, empty key points, empty point text, missing/invalid/unknown/mixed evidence IDs, malformed JSON, unexpected SDK responses, feedback propagation, JSON-safe evidence serialization, input validation, missing API key/model configuration, missing package, and wrapped API/rate-limit/timeout errors without leaked secrets.
- Cover evaluator per-key-point checks and Python-derived `approved`/`needs_revision`/`failed` statuses: valid supported checks, multiple key points/evidence items, unsupported points, mixed supported/unsupported points, missing/duplicate/out-of-range/invalid indexes, invalid booleans/reasons, unknown or uncited supporting IDs, absent/swapped/empty quotes, aggregate model approval without checks, malformed JSON or SDK responses, malformed top-level payloads, feedback/issue propagation, semantic-support prompt requirements, unknown and mixed citations rejected in code without a model call, actual evidence text inclusion, prompt-injection framing, and API/configuration errors never producing approval.

### Pipeline tests (`tests/test_pipeline.py`)

- Use fully mocked asynchronous research and synchronous (or asynchronous) summarize/evaluate stages; no real Tiffin calls, Groq clients, or network.
- An autouse fixture patches `fetch.Fetcher.get`, `server.do_find`/`do_inspect`/`do_open`, and `agents.Groq` to raise if an accidental real call occurs.
- Cover successful first-pass approval, no-evidence with zero model calls, one and two revisions then approval, exhausted revision budget (three attempts maximum), evaluator `needs_revision`/`failed`/malformed/error handling, recoverable programmatic validation and summarizer/evaluator errors with explicit feedback propagation, all-unsupported key points never approved, partial key-point rejection retaining valid points plus a limitation, zero valid key points producing a `null` sanitized report and terminal `failed` when final, sanitized error messages with no secret leakage, unknown report field stripping, exact response shape, call-time default resolution, topic validation, non-blocking off-loop execution of sync stages, direct awaiting of async stages, stage wait timeouts, and `asyncio.CancelledError` propagation without waiting for blocked worker threads.

### FastAPI integration tests (`tests/test_app.py`)

- Use FastAPI's `TestClient` with a fake Tiffin `Fetcher`/warm-up (entered through the wrapped lifespan) and mocked `pipeline.run_pipeline`; no real Tiffin, Groq, or network call occurs.
- An autouse fixture guards `fetch.Fetcher.get`, `server.do_find`/`do_inspect`/`do_open`, `agents.Groq`, and `pipeline.run_pipeline` against accidental real calls.
- Cover route reuse/no duplicates, `/health` response and environment secrecy, `/research` trimming and unchanged pipeline responses for approved/failed/no_evidence, exact HTTP 400 malformed/invalid-topic envelopes, sanitized HTTP 500 pipeline exceptions, `GET /` serving both a temporary HTML fixture via monkeypatched `WEB_INDEX` and the bundled `web/index.html` without leaking environment values, missing dashboard 404 with exact error envelope, unchanged `/find` delegation/error envelope, lifespan fetcher init/close, cleanup on body/startup/shutdown errors, and loopback-only binding in `main()`.

### Dashboard tests (`tests/test_dashboard.py`)

- Execute the inline dashboard script in Node.js's built-in `vm` module against a minimal fake DOM and fake `fetch` provided by `tests/dashboard_harness.js`; no network call, npm package, browser binary, or real API key is used. Tests skip if `node` is unavailable.
- Cover the expected `POST /research` request shape and headers, loading state and duplicate-submit prevention, approved/failed/no-evidence rendering, failed responses with and without a valid report, network/HTTP/JSON/malformed-shape error handling and recovery, empty-topic validation, DOM/textContent-only rendering of HTML-like content, unsafe/non-HTTP(S) URLs remaining non-clickable, and static checks against `innerHTML`, browser storage, secret names, and external script/stylesheet assets.

## Origins and implementation boundaries

- **Integrated unchanged from [`agent-search-engine`](https://github.com/InMostCalmness-Rahul/agent-search-engine):** the Tiffin engine files (`ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`) and their existing engine tests. Preserve them as-is.
- **Independently rewritten in Python based on [`agent-pipeline`](https://github.com/InMostCalmness-Rahul/agent-pipeline):** report generation, evaluation, orchestration, and feedback-driven revision. The original Node.js project is a behavioural and design reference only, not a runtime dependency.
- **New in `research-agent`:** in-process evidence retrieval and normalization (`research.py`), the Groq-backed summarization/evaluation module (`agents.py`), the validation/evaluation/revision pipeline (`pipeline.py`), the FastAPI HTTP integration (`app.py`), the plain HTML/CSS/JavaScript dashboard (`web/index.html`), their tests, and documentation.

The original repositories are acknowledged as sources of inspiration and prior work, not prerequisites for developing or running `research-agent`. Repository links were verified from the original repositories' Git remotes. `research-agent` is an independent project and is not presented as an officially affiliated product of those repositories.

Attribution is not a license grant. Check the redistribution terms of [agent-search-engine](https://github.com/InMostCalmness-Rahul/agent-search-engine) and [agent-pipeline](https://github.com/InMostCalmness-Rahul/agent-pipeline) before public distribution, and check applicable terms before uploading to private third-party hosting. No upstream license permission is asserted here.

## Code organization

Keep the flat layout and do not move engine files.

| File | Origin and status | Role |
| --- | --- | --- |
| `server.py` | Integrated unchanged from `agent-search-engine` — do not modify | FastAPI app, lifespan, `/find`, `/inspect`, `/open`, error envelope, timeouts, logging. |
| `find.py` | Integrated unchanged from `agent-search-engine` — do not modify | Search, source connectors, ranking, findings and trust/why logic. |
| `fetch.py` | Integrated unchanged from `agent-search-engine` — do not modify | Fetching, rendering, account handling, network blocking, caches. |
| `extract.py` | Integrated unchanged from `agent-search-engine` — do not modify | HTML/PDF/text extraction, slices, prompt-injection scrubbing, warnings. |
| `sources.py` | Integrated unchanged from `agent-search-engine` — do not modify | Primary-source lookup connectors. |
| `ask.py` | Integrated unchanged from `agent-search-engine` — do not modify | Manual endpoint exercise script. |
| `research.py` | New in `research-agent` | In-process evidence retrieval and normalization. |
| `agents.py` | New in `research-agent` | Groq summarization and semantic evaluation with validation, prompt safeguards, and predictable errors, independently implementing behaviour inspired by `agent-pipeline`. |
| `pipeline.py` | New in `research-agent` | Validation, sanitization, evaluation, revisions, and terminal response construction with injectable stages. |
| `app.py` | New in `research-agent` | Reuses the Tiffin FastAPI app, wraps lifespan cleanup, adds `/research`, `/health`, and project-relative dashboard serving from `web/index.html` (404 only if missing), and runs on `127.0.0.1` only. |
| `web/index.html` | New in `research-agent` | Self-contained plain HTML/CSS/JavaScript dashboard served at `GET /`: submits research topics, handles loading/errors/retries, renders approved/failed/no-evidence results with `textContent`/DOM nodes, validates HTTP(S) links, and uses no browser storage or external assets. |
| `tests/test_engine.py` | Integrated Tiffin engine tests — preserve unchanged | Baseline Tiffin engine coverage. |
| `tests/test_research.py` | New in `research-agent` | Dedicated fake-based evidence retrieval coverage. |
| `tests/test_agents.py` | New in `research-agent` | Mocked Groq summarize/evaluate tests with no network or real API key. |
| `tests/test_pipeline.py` | New in `research-agent` | Mocked research/summarize/evaluate pipeline tests with no network or real API key. |
| `tests/test_app.py` | New in `research-agent` | Mocked FastAPI route/lifespan/dashboard-serving tests with no network or real API key. |
| `tests/test_dashboard.py` | New in `research-agent` | Network-free dashboard behavior/security tests using Node.js's built-in `vm` and a fake DOM/fetch harness. |
| `tests/dashboard_harness.js` | New in `research-agent` | Minimal fake DOM/fetch scenario harness for `tests/test_dashboard.py`; no npm dependencies. |

New behavior belongs only in new files. Keep additions consistent with the existing flat structure and naming style. Do not modify the original `agent-search-engine` or `agent-pipeline` repositories as part of `research-agent` changes.

## Development workflow

1. Read `AGENTS.md` first. It is the authoritative specification.
2. Inspect the relevant source and tests before editing.
3. Run the baseline test suite before changes and record results.
4. For engine preservation, verify SHA-256 hashes/content of `ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, and `sources.py` before and after work.
5. Make changes only in the approved files for the current step. Treat `agent-search-engine` and `agent-pipeline` as read-only reference repositories, never as runtime dependencies.
6. Add or update fake-based tests alongside new code; keep tests free of external network access.
7. Run the dedicated tests and the complete suite.
8. Review relative documentation links and check that documentation matches the implemented components (and clearly labels any remaining planned work).
9. Do not stage, commit, or push without explicit approval.

## Rules for preserving the integrated Tiffin engine

- Treat all root Tiffin engine files integrated from `agent-search-engine` (`ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`) as immutable during feature work.
- Do not change `/find`, `/inspect`, or `/open` request parsing, replies, error envelope, timeouts, or response schemas.
- Do not add request parameters or reply fields to existing endpoints.
- Do not reimplement existing Tiffin functionality in new modules; call `server.do_find`, `server.do_inspect`, and `server.do_open` in-process.
- Do not create a separate fetcher for default calls; rely on the FastAPI lifespan and `app.state.fetcher`.
- Preserve `server.Fail`, `fetch.Blocked`, timeout, and malformed-reply handling in `research.py`.
- Verify all six engine-file hashes remain unchanged before reporting completion.
- If a change to an engine file appears necessary, stop and report the issue rather than editing it.

## Documentation checks

When editing documentation:

- Verify every command against the actual project and environment.
- Verify API contracts against `server.py` and `AGENTS.md`.
- Verify relative links resolve to real files.
- Keep planned features explicitly labeled as planned.
- Do not include API keys, credentials, personal filesystem paths, or machine-specific information.

## Related documents

- [README.md](../README.md)
- [architecture.md](architecture.md)
- [api.md](api.md)
- [security-and-privacy.md](security-and-privacy.md)
- [AGENTS.md](../AGENTS.md)
