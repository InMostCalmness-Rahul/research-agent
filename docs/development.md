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
- `pytest`

`httpx2==2.18.4` is declared for FastAPI/Starlette's `TestClient`, avoiding its deprecated `httpx` fallback. `agents.py` uses the existing `httpx[http2]` dependency directly against OpenRouter's HTTPS endpoint (`https://openrouter.ai/api/v1/chat/completions`), avoiding the OpenAI SDK's native `jiter` DLL (which is blocked by Windows Application Control in the local environment). The `httpx` client enforces a 55-second total request deadline (a watchdog closes the client at the deadline so a trickling response cannot outlive it) alongside 55-second per-phase timeouts, `HTTPTransport(retries=0)`, and `follow_redirects=False`; pipeline orchestration owns the separate 60-second stage waits (now a safety net), at most two revisions after the initial report, at most one timeout-triggered retry per request (`MAX_TIMEOUT_RETRIES = 1`; a second timeout returns `failed` with the revisions actually performed), and at most one token-limit `finish_reason="length"` retry per request (`MAX_LENGTH_RETRIES = 1`; empty/non-string content or invalid JSON; one identical same-stage retry without consuming a revision, then a second such response returns `failed` with the revisions actually performed). One request-local absolute total deadline (`TOTAL_JOB_DEADLINE = 240.0` s default; `total_deadline` keyword, `None` disables) starts at `run_pipeline()` entry and spans retrieval, summarization, evaluation, revisions, and technical retries; remaining budget is checked before every operation, operation timeouts are capped at it, and expiry returns terminal `failed` with validated partial evidence and current report (or `null`), never `approved` or `no_evidence`, without consuming retry budgets. The deadline is logical: cancellation-resistant coroutines and synchronous `asyncio.to_thread()` workers may outlive the pipeline await and are never forcibly killed. Output and prompt sizes are bounded by `SUMMARIZE_MAX_TOKENS`/`EVALUATE_MAX_TOKENS` and `EVIDENCE_TEXT_LIMIT` (validation still checks quotes against the full evidence text). Stage durations, provider request ids, the sanitized serving model id, the normalized `finish_reason`, response-diagnostic categories, the request-scoped `correlation_id`, the bounded `technical_retries` counter, and bounded deadline fields (`deadline_exhausted`, `deadline_budget_ms`, and on exhaustion `deadline_exhaustion_stage`/`remaining_budget_ms`) are recorded through `metrics.py` to stderr and `logs/metrics.jsonl` when started with `app.main()`, using only whitelisted fields. Automated tests use `httpx.MockTransport` and do not need an API key or network access.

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

`server.py` and `agents.py` load `.env` at import time using `os.environ.setdefault`, so already-set process environment variables take precedence. `.env` is ignored by Git.

`.env.example` contains safe placeholders only. Supply your own `TAVILY_API_KEY` for Tavily-backed search and `OPENROUTER_API_KEY` for live summarization/evaluation (`OPENROUTER_MODEL` defaults to `openrouter/free`). Do not copy real values into the example file or print them in logs.

| Variable | Current use |
| --- | --- |
| `TAVILY_API_KEY` | Read by `find.py` for Tavily web search. If absent, Tavily requests return no results. |
| `OPENROUTER_API_KEY` | Read at call time by `agents.summarize()`/`agents.evaluate()`, which `pipeline.run_pipeline()` orchestrates. `POST /research` invokes the pipeline; `GET /health` and `/` do not. Tests use `httpx.MockTransport`. |
| `OPENROUTER_MODEL` | Optional; defaults to `openrouter/free`. Read at call time by `agents.summarize()`/`agents.evaluate()`. |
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

`app.py` binds Uvicorn to `127.0.0.1` only. `POST /research` calls `pipeline.run_pipeline()` and sends evidence text to OpenRouter when evidence exists; configure `OPENROUTER_API_KEY` (and optionally `OPENROUTER_MODEL`, default `openrouter/free`) before making live model calls. Open `http://127.0.0.1:8787/` in a browser to use the implemented dashboard from `web/index.html`; it requires no build step or external assets. The dashboard sends the entered topic to `POST /research` and displays approved, failed, or no-evidence results without storing them in browser storage. `GET /` returns the documented HTTP 404 only if `web/index.html` is missing. This project is intended for local testing, not production deployment.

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

Collect test names without running:

```powershell
.\.venv\Scripts\python.exe -m pytest --collect-only -q
```

The dashboard behavior tests execute the inline script from `web/index.html` with Node.js's built-in `vm` module and a fake DOM/fetch harness (`tests/dashboard_harness.js`). They require `node` on `PATH` and are skipped if Node.js is unavailable. No npm install or extra package is needed.

Current verified counts (collected counts, verified with `pytest --collect-only -q`):

- Complete suite: **795 passed**.
- Collected tests: 795 total, consisting of 287 integrated Tiffin engine tests, 75 `research-agent` evidence-retrieval tests, 227 OpenRouter-agent tests, 155 pipeline tests, 30 FastAPI integration tests, 7 metrics tests, and 14 dashboard tests.
- `tests/test_engine.py`: 287 passed.
- `tests/test_research.py`: 75 passed.
- `tests/test_agents.py`: 227 passed.
- `tests/test_pipeline.py`: 155 passed.
- `tests/test_app.py`: 30 passed.
- `tests/test_metrics.py`: 7 passed.
- `tests/test_dashboard.py`: 14 passed.

The complete suite runs without warnings. FastAPI/Starlette's `TestClient` uses the declared and installed `httpx2` package instead of the deprecated `httpx` fallback.

### Live integration check status

Live integration tests make real OpenRouter requests and are distinct from the offline automated test suite (`pytest`), which uses `httpx.MockTransport` and fakes and requires no API key or network. One successful live run proves the end-to-end path can succeed; it does not establish statistical reliability or research quality, and it is not a claim of broad production readiness.

- Earlier OpenRouter failures: one live end-to-end run against the direct-`httpx` OpenRouter integration retrieved 4 evidence items and ended `failed` after three summarizer/evaluator responses came back as HTTP 200 but could not be parsed as usable reports (about 174.6 s total). The causes were addressed with a hard 55-second request watchdog deadline, a single timeout-triggered retry policy, and structured response diagnostics: `logs/metrics.jsonl` now records the failure category, serving model id, and `finish_reason` for every OpenRouter request.
- Empty-content `finish_reason=length` failure: a second live run on 2026-12-31 retrieved 5 evidence items in about 10 s but ended `failed` after three HTTP 200 empty-content `finish_reason=length` responses from routed free models (two evaluator calls, then one summarizer call), burning both revisions on evaluator errors. This motivated the separate `MAX_LENGTH_RETRIES = 1` length retry policy.
- Truncated JSON classification correction: a subsequent live run showed the same truncation in non-empty form — an empty-content `finish_reason=length` summarizer response consumed the technical retry, then a retried non-empty truncated-JSON response with `finish_reason=length` was treated as an ordinary summarizer error and consumed a semantic revision. The retry classification now also covers `content_not_json` when `finish_reason=length`.
- First observed successful approved OpenRouter run (2026-12-31): research question "What is an API?"; approximately 5 evidence items retrieved; Find approximately 3.15 s; research duration approximately 6.03 s; first summarization response returned HTTP 200 with `finish_reason=length` and `empty_or_non_string_content`, then a technical summarization retry succeeded; summarizer serving model `nvidia/nemotron-3.5-super-vl:free`; evaluator serving model `particle-ai/particle-1:free`; evaluation succeeded; semantic revisions 0; technical retries 1; total pipeline duration approximately 87.8 s; total deadline budget 240 s; deadline exhausted: false; final pipeline outcome: `approved`.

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
- Cover total-deadline propagation (`deadline_at`): no operation starts after expiry, timeouts are capped at remaining budget, deadline exhaustion before/during find, inspect, and open raises the internal signal with validated partial evidence and deterministic IDs, operation-raised `TimeoutError` and ordinary timeouts stay ordinary while the deadline is active, and external cancellation propagates without deadline metrics.

### OpenRouter-agent tests (`tests/test_agents.py`)

- Use real `httpx.Client` backed by `httpx.MockTransport` and a fake environment key/model; no live HTTP call or real API key.
- An autouse fixture replaces `agents.http_client_factory` with a guard that fails on accidental real client creation.
- Cover summarizer valid reports, field stripping, missing/empty/invalid fields, empty key points, empty point text, missing/invalid/unknown/mixed evidence IDs, malformed HTTP/JSON responses, OpenRouter embedded HTTP-200 error objects, feedback propagation, JSON-safe evidence serialization, input validation, missing API key configuration, default `openrouter/free` model, client timeout/redirect/retry checks, and classified errors (401/402/403/404/408/413/429/500/502/503/504/context-length/timeout/connect) without leaked secrets.
- Cover evaluator per-key-point checks and Python-derived `approved`/`needs_revision`/`failed` statuses: valid supported checks, multiple key points/evidence items, unsupported points, mixed supported/unsupported points, missing/duplicate/out-of-range/invalid indexes, invalid booleans/reasons, unknown or uncited supporting IDs, absent/swapped/empty quotes, aggregate model approval without checks, malformed JSON or HTTP responses, malformed top-level payloads, feedback/issue propagation, semantic-support prompt requirements, unknown and mixed citations rejected in code without a model call, actual evidence text inclusion, prompt-injection framing, and API/configuration errors never producing approval.

### Pipeline tests (`tests/test_pipeline.py`)

- Use fully mocked asynchronous research and synchronous (or asynchronous) summarize/evaluate stages; no real Tiffin calls, OpenRouter HTTP requests, or network.
- An autouse fixture patches `fetch.Fetcher.get`, `server.do_find`/`do_inspect`/`do_open`, and `agents.http_client_factory` to raise if an accidental real call occurs.
- Cover successful first-pass approval, no-evidence with zero model calls, one and two revisions then approval, exhausted revision budget (three attempts maximum), evaluator `needs_revision`/`failed`/malformed/error handling, recoverable programmatic validation and summarizer/evaluator errors with explicit feedback propagation, all-unsupported key points never approved, partial key-point rejection retaining valid points plus a limitation, zero valid key points producing a `null` sanitized report and terminal `failed` when final, sanitized OpenRouter error messages with no secret leakage or stale Groq wording, unknown report field stripping, exact response shape, call-time default resolution, topic validation, non-blocking off-loop execution of sync stages, direct awaiting of async stages, stage wait timeouts, `asyncio.CancelledError` propagation without waiting for blocked worker threads, the shared one-timeout-retry policy, and the separate one-time `finish_reason=length` retry policy (empty/non-string content or invalid JSON; same-stage retry without a revision, shared across stages, independent of timeouts, terminal on the second occurrence, full budget for other invalid responses including invalid JSON with stop/unknown finish reasons, and end-to-end `httpx.MockTransport` retry flows for both content shapes).
- Cover the Phase 2B total deadline: expiry before retrieval and during find/inspect/open/summarize/evaluate; `failed` (never `no_evidence`/`approved`) with exact response shape, partial validated evidence, current sanitized report or `null`, and accurate revisions; no retry or revision after expiry and no timeout/length retry-budget consumption; provider/ordinary/operation-raised timeout classification; external `CancelledError` during research, after the clock passed the deadline, and during deadline cleanup; cancellation-resistant async work discarded; concurrent request isolation; same absolute deadline passed to research; single bounded content-free deadline metrics record; normal approvals recording `deadline_exhausted=False`; and logical-deadline sync worker threads not being killed.

### FastAPI integration tests (`tests/test_app.py`)

- Use FastAPI's `TestClient` with a fake Tiffin `Fetcher`/warm-up (entered through the wrapped lifespan) and mocked `pipeline.run_pipeline`; no real Tiffin, OpenRouter, or network call occurs.
- An autouse fixture guards `fetch.Fetcher.get`, `server.do_find`/`do_inspect`/`do_open`, `agents.http_client_factory`, and `pipeline.run_pipeline` against accidental real calls.
- Cover route reuse/no duplicates, `/health` response and environment secrecy, `/research` trimming and unchanged pipeline responses for approved/failed/no_evidence, exact HTTP 400 malformed/invalid-topic envelopes, sanitized HTTP 500 pipeline exceptions, `GET /` serving both a temporary HTML fixture via monkeypatched `WEB_INDEX` and the bundled `web/index.html` without leaking environment values, missing dashboard 404 with exact error envelope, unchanged `/find` delegation/error envelope, lifespan fetcher init/close, cleanup on body/startup/shutdown errors, and loopback-only binding in `main()`.

### Metrics tests (`tests/test_metrics.py`)

- Pure unit tests of `metrics.py`: no network, no files, no API key.
- Cover the field allowlist (unknown fields such as `topic`, `prompt`, `api_key`, or `evidence` are dropped), text bounds and control-character stripping, invalid/out-of-range values being dropped instead of raised, `record()` never raising when the logger fails, and records with an invalid stage emitting nothing.
- Assert that serialized records never contain key material, topics, prompts, report content, or evidence text.

### Dashboard tests (`tests/test_dashboard.py`)

- Execute the inline dashboard script in Node.js's built-in `vm` module against a minimal fake DOM and fake `fetch` provided by `tests/dashboard_harness.js`; no network call, npm package, browser binary, or real API key is used. Tests skip if `node` is unavailable.
- Cover the expected `POST /research` request shape and headers, loading state and duplicate-submit prevention, approved/failed/no-evidence rendering, failed responses with and without a valid report, network/HTTP/JSON/malformed-shape error handling and recovery, empty-topic validation, DOM/textContent-only rendering of HTML-like content, unsafe/non-HTTP(S) URLs remaining non-clickable, and static checks against `innerHTML`, browser storage, secret names, and external script/stylesheet assets.

## Origins and implementation boundaries

- **Integrated unchanged from [`agent-search-engine`](https://github.com/InMostCalmness-Rahul/agent-search-engine):** the Tiffin engine files (`ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`) and their existing engine tests. Preserve them as-is.
- **Independently rewritten in Python based on [`agent-pipeline`](https://github.com/InMostCalmness-Rahul/agent-pipeline):** report generation, evaluation, orchestration, and feedback-driven revision. The original Node.js project is a behavioural and design reference only, not a runtime dependency.
- **New in `research-agent`:** in-process evidence retrieval and normalization (`research.py`), the OpenRouter-backed summarization/evaluation module (`agents.py`), the validation/evaluation/revision pipeline (`pipeline.py`), the FastAPI HTTP integration (`app.py`), the plain HTML/CSS/JavaScript dashboard (`web/index.html`), their tests, and documentation.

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
| `agents.py` | New in `research-agent` | OpenRouter summarization and semantic evaluation via `httpx`, with validation, prompt safeguards, and predictable errors, independently implementing behaviour inspired by `agent-pipeline`. |
| `pipeline.py` | New in `research-agent` | Validation, sanitization, evaluation, revisions, and terminal response construction with injectable stages. |
| `metrics.py` | New in `research-agent` | Allowlisted, bounded per-stage metrics emitted on the `research_agent.metrics` logger; never records keys, topics, prompts, evidence, or model output. |
| `app.py` | New in `research-agent` | Reuses the Tiffin FastAPI app, wraps lifespan cleanup, adds `/research`, `/health`, and project-relative dashboard serving from `web/index.html` (404 only if missing), installs metrics handlers, and runs on `127.0.0.1` only. |
| `web/index.html` | New in `research-agent` | Self-contained plain HTML/CSS/JavaScript dashboard served at `GET /`: submits research topics, handles loading/errors/retries, renders approved/failed/no-evidence results with `textContent`/DOM nodes, validates HTTP(S) links, and uses no browser storage or external assets. |
| `tests/test_engine.py` | Integrated Tiffin engine tests — preserve unchanged | Baseline Tiffin engine coverage. |
| `tests/test_research.py` | New in `research-agent` | Dedicated fake-based evidence retrieval coverage. |
| `tests/test_agents.py` | New in `research-agent` | Mocked OpenRouter summarize/evaluate tests (`httpx.MockTransport`) with no network or real API key. |
| `tests/test_pipeline.py` | New in `research-agent` | Mocked research/summarize/evaluate pipeline tests with no network or real API key. |
| `tests/test_app.py` | New in `research-agent` | Mocked FastAPI route/lifespan/dashboard-serving tests with no network or real API key. |
| `tests/test_metrics.py` | New in `research-agent` | Metrics allowlist, bounds, and never-raise tests; no network, files, or API key. |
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
- [analytics-and-dashboard.md](analytics-and-dashboard.md)
- [../ROADMAP.md](../ROADMAP.md)
- [AGENTS.md](../AGENTS.md)


## Local Application and Frontend Testing

Follow the "Run Locally" steps in [README.md](../README.md) and the sections above for environment setup, dependency installation, and starting the application; they are not repeated here. What follows is the local verification workflow on top of a running app.

### Running a research query

Use the dashboard form with:

```text
What is prompt injection, how does it work, and what are the main ways to defend against it?
```

Live `/research` requests perform external retrieval and OpenRouter calls. Free models (`openrouter/free`) have rate limits and intermittent availability; this app does not fall back to paid models automatically. Do not run live requests in automated CI without approved credentials.

### Health and invalid-request checks

```powershell
Invoke-RestMethod http://127.0.0.1:8787/health
```

Invalid topic example:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8787/research -ContentType "application/json" -Body '{"topic":""}'
```

Expected: HTTP 400 with `{"error":{"code":"invalid_request","message":"'topic' must be a non-empty string."}}`.

### Frontend acceptance checklist

Automated coverage exists in `tests/test_app.py` and `tests/test_dashboard.py` (simulated DOM/Node.js `vm`, no real browser). Manual browser verification is still required for:

- Dashboard loads successfully.
- Research question can be submitted.
- Loading indicator appears.
- Duplicate submissions are prevented.
- Successful reports render.
- Evidence and citations display correctly.
- Source URLs behave correctly.
- Evaluation status and revision count display.
- Limitations and warnings are visible.
- Failed responses are handled.
- No-evidence responses are handled.
- Empty input is rejected.
- Dashboard remains usable on narrow screens.

### Shutting down

Press `Ctrl+C` in the terminal running Uvicorn.

## Troubleshooting

- Port already in use: rerun with `--port 9000` or stop the process using port 8787.
- Python or virtual environment not found: use `py -m venv .venv` and `.\.venv\Scripts\python.exe`.
- Missing environment variables: create `.env` from `.env.example`; `TAVILY_API_KEY` absence makes Tavily return no results; missing `OPENROUTER_API_KEY` causes `POST /research` to fail with `configuration_error`. `OPENROUTER_MODEL` defaults to `openrouter/free`.
- Invalid API keys (HTTP 401): reported as `authentication_error` with safe error feedback; exception details and keys are not exposed.
- Insufficient credits (HTTP 402), permissions (HTTP 403), unavailable model/provider (HTTP 404/503), or context limits (HTTP 413/context 400): each maps to a distinct sanitized error code; no paid fallback is used.
- OpenRouter rate limits (HTTP 429) or timeouts (HTTP 408/504 or 55 s timeout): pipeline returns a failed result with sanitized feedback; no report is approved after an error. Token-limit HTTP 200 responses with `finish_reason=length` (empty/non-string content or invalid JSON) get one bounded same-stage retry before the request ends as `failed`; they are never approved.
- Request ends `failed` with feedback mentioning the total pipeline deadline and `logs/metrics.jsonl` shows `deadline_exhausted: true` plus `deadline_exhaustion_stage`: the default 240-second total pipeline budget was exhausted. This is not a content defect and no further retry/revision runs; raise `run_pipeline(..., total_deadline=...)` if a longer local budget is needed. The deadline is logical, so cancellation-resistant async work or a synchronous worker thread may still finish briefly in the background after the response returns; worker threads are never forcibly killed.
- Search API failures or empty results: `/research` may return `no_evidence`; no OpenRouter call is made in that path.
- Switching models: change `OPENROUTER_MODEL` in `.env` (for example to another OpenRouter model ID) and restart `app.py`.
- Dashboard not loading: confirm `web/index.html` exists; otherwise `GET /` returns 404 `{"error":{"code":"not_found","message":"Dashboard not found."}}`.
- Backend connection errors: confirm the app is running on `127.0.0.1:8787` and no proxy/firewall blocks localhost.
