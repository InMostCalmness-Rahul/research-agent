# Changelog

No release versions or dates have been assigned. Entries are grouped by completed project steps.

## Unreleased

### OpenRouter migration via direct httpx client

- Diagnosed why the attempted OpenAI-SDK OpenRouter migration still displayed `Summarizer error (configuration_error): Groq configuration is missing or invalid.`:
  1. `openai==1.58.1` failed to import in `.venv` because Windows Application Control blocked its required native dependency `jiter==0.21.0` (`jiter.cp314-win_amd64.pyd`); `agents.py` silently caught `ImportError` and set `OpenAI = None`, raising `AgentConfigurationError`.
  2. `pipeline.py`'s `safe_messages` still mapped `configuration_error` (in commit `f711e7b`) and `api_error` / `rate_limit` / `timeout` (even after the partial edit) to Groq wording, and `web/index.html` / active docs still referenced Groq.
- Replaced the OpenAI SDK client in `agents.py` with direct HTTPS requests via the existing `httpx` dependency (`https://openrouter.ai/api/v1/chat/completions`, `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` defaulting to `openrouter/free`, `REQUEST_TIMEOUT = 55.0`, `HTTPTransport(retries=0)`, `follow_redirects=False`, `.env` loaded once at import with `os.environ.setdefault`). Removed `openai==1.58.1` from `requirements.txt`. No packages were installed or uninstalled.
- Implemented distinct error classes and codes (`authentication_error` 401, `payment_required` 402, `permission_error` 403, `model_unavailable` 404/503, `context_length` 413/context 400, `rate_limit` 429, `timeout` 408/504/network timeout, `api_error`, `invalid_response`) and handled OpenRouter HTTP 200 payloads containing an `error` object without exposing raw provider error text, API keys, or evidence.
- Updated `pipeline.py` error messages and docstrings, `app.py` docstring, `web/index.html` privacy notice, active docs (`README.md`, `AGENTS.md`, `docs/api.md`, `docs/architecture.md`, `docs/development.md`, `docs/security-and-privacy.md`), and tests. Preserved historical Groq entries below.
- Updated `tests/test_agents.py`, `tests/test_pipeline.py`, `tests/test_app.py`, and `tests/test_dashboard.py` to exercise real `httpx.Client` with `httpx.MockTransport` (no fake SDK hiding import failures) and assert OpenRouter error messages and privacy disclosure.

### Local-use and private-repository preparation (Step 6F, 2026-12-30)

- Expanded `.gitignore` for real environment files, virtual environments, Python/test caches, logs, local databases, temporary/build artifacts, IDE files, and operating-system files while keeping `.env.example` trackable.
- Clarified `.env.example` with variable descriptions and safe placeholders only; no credentials were copied or added.
- Updated `README.md`, `AGENTS.md`, and all `docs/` pages to describe the implemented Python/FastAPI/Tiffin/Groq flow, Windows PowerShell setup, the existing local Groq 1.7.0 installation, the 55-second SDK timeout with retries disabled, and current local-use limitations.
- Recorded the successful Step 6E local integration check without presenting one request as evidence of broad retrieval quality: its approved PEP 8 report used one 35-character evidence passage and made a correspondingly narrow claim.
- Documented that Tiffin call exceptions can be collapsed into `no_evidence`, synchronous worker threads may continue after timeout/cancellation, and attribution is not a license grant. No upstream licensing permission is asserted.
- The Step 6D entry below records historical environment state; its note that Groq was not yet installed is superseded by the Step 6E verification above.
- No application code, dependencies, Tiffin engine files, or Git history were changed in this preparation.
- Final checks: **629 tests passed**; `pip check` found no broken requirements; `git diff --check` passed (with line-ending normalization warnings); `.env` and `.env.*` are ignored while `.env.example` is not; 33 internal Markdown file links resolved; the tracked/unignored-file scan found no high-confidence secret candidates or local absolute paths. The current six Tiffin SHA-256 values are unchanged from the prior successful comparison to the original checkout; that checkout was not present for a second direct comparison during this pass.

### Full-codebase cleanup and reliability pass (Step 6D)

- Added `REQUEST_TIMEOUT = 55.0` to `agents.py` (just under `pipeline.py`'s 60.0 s wait timeouts) and constructed the client with `Groq(api_key=api_key, timeout=REQUEST_TIMEOUT, max_retries=0)` so SDK retries are disabled and live synchronous SDK calls are bounded to a single timeout window (`pipeline.py` still owns retries within its 3-attempt revision budget). Verified constructor signature against installed `groq==1.7.0`.
- Added loopback-appropriate security headers (`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and a strict `Content-Security-Policy` permitting only inline style/script and same-origin `fetch`) when `app.py` serves `web/index.html`.
- Removed the unused `--header-bg` CSS custom property from `web/index.html` and rendered the already-validated response `topic` safely via `textContent` in `#outcome-topic`.
- Consolidated duplicated inline fake Groq client setup in `tests/test_pipeline.py`, added SDK timeout assertions in `tests/test_agents.py`, added CSP/security-header assertions in `tests/test_app.py`, and added `outcome-topic` XSS and embedded-credential URL checks in `tests/test_dashboard.py` / `tests/dashboard_harness.js`.
- Corrected stale documentation: updated `AGENTS.md` to reflect that `groq==1.7.0` is declared in `requirements.txt` (still not installed in `.venv`), clarified the Git-history note below (a local root commit `d97f5e9` exists; no remote is configured and no push has occurred), and aligned architecture, security, development, and README docs with Steps 6B–6D.
- Verification: complete suite **629 passed** with 0 warnings; `pip check` reported no broken requirements; all six Tiffin engine SHA-256 hashes unchanged. No packages installed; no staging, commits, or pushes performed during Step 6D.

### Harden evidence and citation validation (Step 6C)

- Consolidated evidence-lookup and report validation into `agents.prepare_evidence()` and `agents.validate_and_sanitize_report()` (0-based key-point indexes), shared by `pipeline.py`.
- Enforced unique (trimmed) `evidence_ids`, unique `supporting_evidence_ids`, unique `supporting_quotes`, and both-direction exact quote anchoring (every supporting evidence ID must have its own exact verbatim quote in its own evidence text when `supported` is `true`).
- Preserved `agents.summarize()`'s strict contract (raises `AgentValidationError` whenever any key point is invalid) while attaching `sanitized_report` and `feedback` so `pipeline.py` can re-verify and evaluate retained valid points without duplicating validation logic.
- Aligned duplicate evidence ID handling: `pipeline._evidence_lookup()` now rejects duplicate IDs (returning `no_evidence` with zero model calls) instead of silently keeping the first occurrence.
- Removed duplicated helper logic in `research.py` (`_date` merged into `_non_empty_string`; `_warnings()` delegates deduplication to `_merge_warnings()`).
- Added 18 regression tests across `tests/test_agents.py` (+12) and `tests/test_pipeline.py` (+6). Complete suite **627 passed**.

### Non-blocking Groq operations (Step 6B)

- Moved synchronous `summarize`/`evaluate` calls in `pipeline.py` off the event loop via `asyncio.to_thread()` (while awaiting async callables directly).
- Added `SUMMARIZE_TIMEOUT = 60.0` and `EVALUATE_TIMEOUT = 60.0` (overridable keyword-only args; `None` disables), sanitized `TimeoutError` feedback, and explicit `asyncio.CancelledError` propagation. Documented that timing out or cancelling stops awaiting on the event loop and cannot forcibly terminate an already-running synchronous thread.
- Added 9 tests in `tests/test_pipeline.py` covering off-loop execution, event-loop responsiveness, async injected stages, timeouts, timeout exhaustion, cancellation, and worker-thread exception sanitization. Complete suite **609 passed**.

### Test client deprecation warning resolution

- Added `httpx2==2.18.4` to `requirements.txt` and installed it into `.venv` so FastAPI/Starlette's `TestClient` uses Starlette's supported `httpx2` integration instead of emitting `StarletteDeprecationWarning` for falling back to `httpx`. Installation also added pure-Python dependencies `httpcore2==2.18.4` and `truststore==0.10.5`; no existing packages were downgraded or upgraded.
- Updated `README.md` and `docs/development.md` to list `httpx2==2.18.4`, document its role for `TestClient`, and remove the outdated note that the suite emits the deprecation warning.
- Verification: complete suite **600 passed** with no warnings; all six Tiffin engine SHA-256 hashes unchanged. No backend/API contracts, engine files, or reference repositories changed. *(Historical note: this repository currently has a single initial root commit `d97f5e9` dated `2026-12-30` containing the Step 5B baseline and `httpx2` update; no Git remote is configured and no push has occurred.)*

### Web dashboard (`web/index.html`, Step 5B)

- Added `web/index.html`, a responsive plain HTML/CSS/JavaScript dashboard served by the existing `GET /` route. It submits trimmed topics to `POST /research`, shows a loading state while requests run, prevents duplicate submissions, supports error recovery/retry, and distinctly renders `approved`, `failed`, and `no_evidence` outcomes.
- Dashboard results include the report title/takeaway/key points with evidence citations, limitations, evaluation status/feedback/revision count, and evidence items with ID, title, URL, date, trust, warnings, and opened slice text. Failed outputs are explicitly labeled unapproved and hide the report panel when `report` is `null`.
- Security/safety behavior: all API-provided and error strings are rendered with `textContent`/DOM creation only (no `innerHTML`); malformed responses and HTTP/network/JSON/shape errors are handled without partial approval; only validated `http:`/`https:` URLs with a hostname and no embedded credentials become clickable links; external links use `_blank` with `noopener noreferrer`; browser storage is not used; no frameworks, build step, CDN, external assets, or secrets are included.
- Added `tests/dashboard_harness.js` (minimal fake DOM/fetch harness using Node.js's built-in `vm`) and `tests/test_dashboard.py` with 14 network-free tests covering request shape, loading/duplicate-submit prevention, approved/failed/no-evidence states, failed-with-null-report rendering, network/HTTP/JSON/malformed-shape errors with recovery, empty-topic validation, safe rendering of HTML-like content, unsafe URL handling, and static checks for DOM safety, storage, secrets, and external assets.
- Updated `tests/test_app.py` with a test that `GET /` serves the bundled `web/index.html` without leaking environment values, while retaining the temporary-fixture serving test and exact missing-dashboard 404 coverage (`tests/test_app.py` now 30 tests).
- Updated `README.md`, `docs/architecture.md`, `docs/api.md`, `docs/development.md`, and `docs/security-and-privacy.md` to mark the dashboard implemented and document its running, functionality, security, testing, and limitations.
- Cleanup audit across all project modules, tests, docs, configuration, dependencies, imports, functions/classes, and constants: confirmed no unused Python imports; removed one unreferenced dashboard CSS selector and an arbitrary textarea `maxlength` not required by the API contract; retained all other code because it is used or part of documented/compatibility behavior. No backend/API contract, engine, dependency, or reference-repository changes.
- Verification: complete suite **600 passed** (287 Tiffin engine tests, 62 evidence-retrieval tests, 144 Groq-agent tests, 63 pipeline tests, 30 FastAPI integration tests, and 14 dashboard tests; 1 pre-existing third-party Starlette/httpx deprecation warning); all six Tiffin engine SHA-256 hashes matched the recorded baseline. No dependency installs, staging, commits, or pushes.

### Repository cleanup audit (documentation consistency)

- Corrected stale documentation and docstrings that described Python agent/pipeline work as in progress, `agents.py` as not wired to HTTP, evaluator approval as sentence-level, and `pipeline.py`/`app.py` as remaining planned work. Documentation now matches the implemented per-key-point evaluator, `pipeline.py` orchestration, and `POST /research` integration.
- No runtime behavior, API contracts, tests, dependencies, or Tiffin engine files changed.
- Verification: complete suite **585 passed** (1 pre-existing third-party Starlette/httpx deprecation warning); all six Tiffin engine SHA-256 hashes matched the recorded baseline.

### FastAPI application and HTTP integration (`app.py`, Step 5A)

- Added `app.py`, reusing the existing Tiffin FastAPI `app` from `server.py` without creating a second application or fetcher, and preserving `/find`, `/inspect`, and `/open` behavior unchanged.
- Wrapped `server.life` with an application lifespan that initializes `app.state.fetcher` exactly once and guarantees cleanup on normal shutdown, application-body exceptions, startup errors after fetcher creation, and shutdown close errors.
- Added `GET /health`, returning only `{"status": "ok"}` for local process liveness without exposing environment values, API keys, exception details, or claiming external-service health.
- Added `POST /research`, validating JSON object bodies and trimmed non-blank string `topic` with HTTP 400 and the exact `invalid_request` envelope; valid topics delegate unchanged to `pipeline.run_pipeline()`. Unexpected pipeline exceptions return a generic safe HTTP 500 `internal` envelope with no secrets or exception details.
- Added project-relative `GET /` that serves `web/index.html` when present and returns the documented HTTP 404 `not_found` envelope when absent, and `--port` CLI binding Uvicorn only to `127.0.0.1`. The dashboard frontend (`web/index.html`) remains planned and is not included.
- Added `tests/test_app.py` with 29 mocked, network-free tests covering route reuse, `/health` secrecy, `/research` delegation and unchanged responses for approved/`failed`/`no_evidence`, exact malformed/invalid-topic 400 envelopes, sanitized pipeline exceptions, dashboard serving with a temporary HTML fixture via monkeypatched `WEB_INDEX` and missing-file 404, unchanged `/find` delegation/error mapping, fetcher init/close and error cleanup paths, and loopback-only binding. Tests do not depend on a committed dashboard HTML file.
- Updated documentation to mark `app.py`, `POST /research`, and `GET /health` implemented, while documenting that `GET /` currently returns the documented 404 until the planned dashboard frontend creates `web/index.html`.
- Removed an out-of-scope placeholder `web/index.html` identified during Step 5A audit review so the documented missing-file behavior is exercised by default and no dashboard frontend is prematurely included.
- Verification: `tests/test_app.py` **29 passed**; complete suite **585 passed** (1 pre-existing third-party Starlette/httpx deprecation warning). No changes to engine files, `research.py`, `agents.py`, `pipeline.py`, `requirements.txt`, or reference repositories; no staging, commits, or pushes.

### Research pipeline (`pipeline.py`, Step 4)

- Added `pipeline.py` with `async run_pipeline(topic, *, research_fn=None, summarize_fn=None, evaluate_fn=None)` orchestrating `research.research()`, `agents.summarize()`, programmatic report validation/sanitization, `agents.evaluate()`, and at most two revisions after the initial report. Defaults resolve at call time for straightforward mocking.
- Implemented the exact `/research` response contract (`status`, `topic`, `report`, `evidence`, `evaluation`) for `approved`, `failed`, and `no_evidence`; malformed/raising research returns `no_evidence` with no model calls.
- Programmatic validation requires valid top-level report strings/limitations/key-point list, non-empty key-point text and evidence IDs, and known evidence IDs. Key points citing unknown IDs (including mixed valid/unknown lists) are rejected entirely; valid points are retained with a limitation describing rejected points, while malformed reports or zero valid key points produce a `null` sanitized report, skip evaluation, and generate validation feedback.
- Evaluator results are shape-checked before use; only Python-derived `approved`, `needs_revision`, and `failed` statuses are respected. Evaluator errors, malformed replies, `failed` statuses, or approvals with unresolved issues are never approved and become explicit feedback for the next attempt. Programmatic rejection feedback is combined with evaluator/error feedback when revising.
- Enforced the three-attempt maximum (initial report plus two revisions) across summarizer errors, malformed summarizer output, programmatic rejection, evaluator errors, malformed evaluator output, `failed` evaluations, and `needs_revision` results. Exhaustion returns terminal `failed` with revisions `2`, the final attempt's sanitized report or `null`, and the last explicit feedback.
- Sanitized error feedback uses stable agent error codes and safe messages; arbitrary exception text, API keys, and unknown report fields/URLs/dates/trust/sources are not returned.
- Added `tests/test_pipeline.py` with 63 fully mocked, network-free tests covering first-pass approval, no-evidence zero-model-call behavior, one/two revisions then approval, exhausted budgets, evaluator `needs_revision`/`failed`/error/malformed handling, recoverable summarizer errors, malformed/unknown-ID reports, partial rejection limitations, zero-valid-point null reports, all-unsupported claims never approved, sanitized errors/response shape, call-time defaults, and topic validation.
- Updated documentation to mark `pipeline.py` implemented while keeping `app.py`, `/research`, `/health`, and the dashboard planned.
- Verification: `tests/test_pipeline.py` **63 passed**; complete suite **556 passed** (1 pre-existing third-party deprecation warning). No changes to engine files, `research.py`, `agents.py`, `requirements.txt`, or reference repositories; no staging, commits, or pushes.

### Evaluator evidence verification (Step 3.1)

- Changed the `evaluate()` model response contract to structured per-key-point checks: `key_point_checks` with zero-based `index`, boolean `supported`, non-empty `reason`, `supporting_evidence_ids`, and `supporting_quotes`, plus top-level `feedback` and `issues`. Removed reliance on a model-supplied aggregate `status`.
- Added Python-side validation in `agents.py`:
  - exactly one check per report key point, with no missing, duplicate, out-of-range, or non-integer indexes;
  - real boolean `supported` and non-empty `reason`;
  - supporting evidence IDs must exist and belong to that key point's original citations;
  - supporting quotations must be non-empty strings and appear exactly as substrings of the supporting evidence item text;
  - supported points require at least one valid supporting ID and exact quote.
- Python now derives the public `{status, feedback, issues}` result: `approved` only when every key point has a valid supported check with valid anchors and no unresolved issues; `needs_revision` for unsupported points, invalid/missing anchors, malformed checks, or unresolved model issues; `failed` for unusable parseable evaluator payloads. SDK/JSON errors, API errors, and configuration errors still raise the existing exception hierarchy and never produce approval.
- Updated evaluator prompt to require per-point checks, exact verbatim quotations restricted to cited evidence, and no aggregate status; preserved JSON-delimited untrusted evidence and prompt-injection-ignore instructions.
- Expanded `tests/test_agents.py` to 144 mocked tests covering valid supported checks, multiple key points/evidence, unsupported and mixed points, missing/duplicate/out-of-range/invalid indexes, invalid booleans/reasons, unknown or uncited supporting IDs, absent/swapped/empty quotes, aggregate-approval rejection, top-level malformed payloads, feedback/issue propagation, API/config errors, and existing citation/prompt-injection checks.
- Updated README, architecture, development, and security documentation to describe the per-point evaluator contract and note that exact quote matching is an evidence-anchor check, not mathematical proof of semantic entailment; semantic judgement remains LLM-assisted.
- Verification: `tests/test_agents.py` **144 passed**; complete suite **493 passed** (1 pre-existing third-party deprecation warning). No changes to `summarize()`, engine files, `research.py`, dependencies, or reference repositories; no staging, commits, or pushes.

### Groq agent module (`agents.py`)

- Added `agents.py` with Groq-backed `summarize(topic, evidence, feedback=None)` and `evaluate(topic, evidence, report)` using `GROQ_API_KEY` and `GROQ_MODEL` from the environment at call time.
- Added structured JSON requests (`response_format={"type": "json_object"}`), strict schema/citation validation and sanitization, stripping of unknown model fields, and explicit predictable exception types (`AgentConfigurationError`, `AgentInputError`, `AgentAPIError`, `AgentRateLimitError`, `AgentTimeoutError`, `AgentResponseError`, `AgentValidationError`; all derived from `AgentError`).
- JSON-encoded all evidence/topic/report/feedback payloads in user prompts and added explicit system-prompt rules treating evidence as untrusted data, ignoring embedded instructions, citing only supplied evidence IDs, and reporting missing support as limitations. Prompt-level defenses are not a complete guarantee; code-level validation remains authoritative.
- `evaluate()` validates report structure and rejections for unknown or mixed citations in code before any Groq call, requires checking each claim against actual cited evidence text, and never approves malformed responses or API errors.
- No retry or revision loop is implemented in `agents.py`; no HTTP route or pipeline calls it yet.
- Added `tests/test_agents.py` with 95 mocked, network-free tests covering summarizer validation/error paths, feedback propagation, safe evidence serialization, configuration, evaluator verdict parsing, semantic-support requirements, unknown/mixed citations, prompt-injection framing, and API errors never producing approval.
- Declared `groq==1.7.0` in `requirements.txt`; the package was not installed automatically during this step and automated tests need no Groq package, key, or network.
- Updated documentation to mark `agents.py` implemented and `groq` declared, while keeping `pipeline.py`, `/research`, `/health`, and the dashboard clearly planned.
- Verification: `tests/test_agents.py` **95 passed**; complete suite **444 passed** (1 pre-existing third-party deprecation warning). Engine files and `research.py` unchanged; no commits, staging, or pushes made.

### Documentation foundation and project identity

- Added project documentation:
  - `README.md`
  - `docs/architecture.md`
  - `docs/api.md`
  - `docs/development.md`
  - `docs/security-and-privacy.md`
  - `CHANGELOG.md`
- Documented implemented Tiffin endpoints, current evidence retrieval, planned report/evaluation/dashboard components, setup, testing, and security/privacy guidance.
- Clarified the standalone `research-agent` identity and origins: the Tiffin engine is integrated unchanged from `agent-search-engine`, while report generation, evaluation, and feedback-driven revision are being independently rewritten in Python based on `agent-pipeline`'s behaviour and design. Neither original repository is a runtime dependency.
- Added verified repository links and separated integrated, independently rewritten, and new `research-agent` functionality in the documentation.
- No application behavior or engine files changed.
- Complete test suite after documentation work: **349 passed** (1 third-party deprecation warning).

### Evidence retrieval implementation and budget correction

- Added `research.py`, which calls existing Tiffin functions `server.do_find`, `server.do_inspect`, and `server.do_open` in-process.
- Added defensive reply validation, independent per-call timeouts (`FIND_TIMEOUT = 19.0`, `INSPECT_TIMEOUT = 58.0`, `OPEN_TIMEOUT = 58.0`), deterministic evidence IDs (`e1`, `e2`, ...), and metadata aggregation:
  - URL, title, and trust from `/find`;
  - date from `/open` falling back to `/find`, else `null`;
  - deduplicated union of `/inspect` and `/open` warnings;
  - only opened slice `content` becomes evidence `text`.
- Preserved page order (`/find` result order, then `/inspect` outline order) and skipped duplicate slice IDs within a page.
- Added `tests/test_research.py` using fake Tiffin functions and an autouse guard against real fetcher/engine calls.
- Initial Step 2 verification: **337 passed** overall and **50 passed** in `tests/test_research.py` (baseline before new code was **287 passed**).
- Corrected the slice-budget logic after review: `/open` attempts are now tracked explicitly, and every attempted `/open` call (including failures, timeouts, malformed replies, and empty content) consumes the global extra-slice budget. The first valid slice of every successfully inspected page remains guaranteed.
- Added regression coverage for repeated failed/timed-out opens, bounded attempts, and guaranteed first-slice attempts for valid pages; updated budget expectations. Dedicated research tests then passed **62** tests and the complete suite passed **349** tests.

### Project baseline

- Existing Tiffin engine files preserved unchanged: `ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`.
- Existing engine endpoints: `POST /find`, `POST /inspect`, `POST /open` in `server.py`.
- Existing engine test suite `tests/test_engine.py`: **287 passed** at the recorded baseline (including parametrized cases).
- At the recorded baseline, `requirements.txt` covered the engine and tests; `groq` was not yet listed or installed.

### Remaining planned work (not implemented)

- Installing the declared `groq==1.7.0` dependency into the project virtual environment when moving to live Groq calls.
