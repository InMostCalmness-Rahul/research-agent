# Architecture

## Purpose and current scope

`research-agent` is an independent, Python-based AI research application. Its intended end-to-end workflow is:

```text
research question -> source discovery -> source inspection -> evidence extraction
-> AI report generation -> evidence and citation validation -> report evaluation
-> feedback-driven revision -> final report and evidence -> web dashboard
```

The goal is one cohesive application for evidence gathering, AI-assisted report generation, citation validation, iterative revision, and a web dashboard. This document describes the **implemented components**: the integrated Tiffin engine, `research.py`, `agents.py`, `pipeline.py`, the HTTP integration in `app.py`, and the plain HTML/CSS/JavaScript dashboard in `web/index.html` served at `GET /`.

## Origins and implementation boundaries

| Category | Details |
| --- | --- |
| Integrated from [`agent-search-engine`](https://github.com/InMostCalmness-Rahul/agent-search-engine) | The Tiffin engine files (`ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`) and their existing tests are integrated unchanged. They provide search and source discovery, page inspection, slice extraction, and evidence metadata and warnings. |
| Independently rewritten in Python based on [`agent-pipeline`](https://github.com/InMostCalmness-Rahul/agent-pipeline) | AI agent orchestration, research report generation, evaluation, and feedback-driven revision are implemented in Python based on the behaviour and design of the original Node.js pipeline. That pipeline is a reference only and is not a runtime dependency. |
| New in `research-agent` | The in-process evidence retrieval and normalization layer (`research.py`), the OpenRouter-backed summarization/evaluation module (`agents.py`), the validation/evaluation/revision orchestration pipeline (`pipeline.py`), the FastAPI HTTP integration (`app.py`), the plain HTML/CSS/JavaScript dashboard (`web/index.html`), their tests, and related documentation. |

The original repositories are acknowledged as sources of inspiration and prior work, not as prerequisites for using `research-agent`. Repository links were checked against the available original Git remotes. `research-agent` is an independent project and is not presented as an officially affiliated product of those repositories. Attribution is not a license grant: upstream redistribution terms must be checked before public distribution, and applicable terms should be checked before third-party private hosting. No upstream license permission is asserted here.

## High-level architecture

### Implemented today

```text
Client / ask.py / Browser
   |
   v
server.py (FastAPI app, integrated unchanged)
   |  POST /find   POST /inspect   POST /open
   |  lifespan creates app.state.fetcher
   |
   +<-- app.py (reuses server.app; wraps lifespan for reliable cleanup)
          GET /health                  --> {"status": "ok"}
          GET /                        --> web/index.html (implemented dashboard; 404 only if missing)
          POST /research               --> pipeline.run_pipeline(trimmed topic)
                                             |
                                             v
                              pipeline.py (implemented)
                                research.py --> defensive evidence
                                agents.summarize(topic, evidence, structured_feedback)
                                  --> programmatically validated/sanitized report
                                agents.evaluate(topic, evidence, report)
                                  --> Python-derived verdict
                                revision loop: max 2 revisions after initial report
                                             |
                                             v
                              JSON /research response:
                                status, topic, report, evidence, evaluation

  Tiffin engine internals used by server.py:
    find.py     search, source connectors, ranking and trust/why fields
    fetch.py    HTTP/browser fetching, public-IP checks, account handling
    extract.py  HTML/PDF/text parsing, slices, prompt-injection scrubbing
    sources.py  primary-source connectors (SEC, case law, standards, releases)
```

`POST /research` sends evidence text to OpenRouter via `agents.summarize()`/`agents.evaluate()` when evidence exists. The `no_evidence` path, `GET /health`, and `GET /` make no OpenRouter call. `GET /health` reports only local process liveness, not the health of OpenRouter, Tavily, or external sites.

## Component responsibilities

| Component | Status | Responsibility |
| --- | --- | --- |
| `server.py` | Implemented (integrated) | FastAPI app and Tiffin endpoints from `agent-search-engine`. Defines the lifespan that creates `app.state.fetcher`, validates request fields, maps errors to the HTTP error envelope, logs requests, and exposes `do_find`, `do_inspect`, `do_open`, and `Fail`. |
| `find.py` | Implemented (integrated) | Tiffin web/source search, candidate ranking, trust and `why` explanations, page reading for search, and slice ranking/focus selection. Uses Tavily when configured and primary-source connectors. |
| `fetch.py` | Implemented (integrated) | Tiffin HTTP fetching with public-network checks, optional Playwright rendering, stylesheet loading, account-scoped login/cookies, page caching, and `Blocked` errors. |
| `extract.py` | Implemented (integrated) | Tiffin HTML/PDF/text parsing into slice documents, hidden-text removal, prompt-injection scrubbing, detection of some login/not-found conditions via `server.py`, and warning generation. |
| `sources.py` | Implemented (integrated) | Tiffin primary-source lookups that need no API key, such as SEC filings, case law, standards, and release notes. |
| `ask.py` | Implemented (integrated) | Tiffin manual helper that sends requests to a running server on `127.0.0.1:8787`. |
| `research.py` | Implemented (new) | In-process evidence collection through `server.do_find`, `do_inspect`, and `do_open`. Returns normalized evidence items or `[]`. |
| `agents.py` | Implemented (new) | OpenRouter-backed `summarize(topic, evidence, feedback=None)` and `evaluate(topic, evidence, report)` via direct `httpx` requests to `https://openrouter.ai/api/v1/chat/completions`, with structured JSON, strict validation, prompt safeguards, and predictable exceptions, independently implementing behaviour inspired by `agent-pipeline`. Revision feedback accepts the bounded `RevisionFeedback` object; a legacy string is treated as untrusted caller feedback. |
| `pipeline.py` | Implemented (new) | Orchestrates `research.py`, programmatic report validation/sanitization, `agents.summarize()`, `agents.evaluate()`, and at most two revisions after the initial report. Produces the exact `/research` response object with sanitized errors and feedback. |
| `app.py` | Implemented (new) | Reuses the existing FastAPI `app` from `server.py`, wraps its lifespan so `app.state.fetcher` is initialized/closed once and cleanup runs on startup/shutdown/body errors, adds `POST /research` and `GET /health`, serves `web/index.html` from a project-relative path (returning the documented 404 only if the file is missing), and binds Uvicorn to `127.0.0.1` only. Keeps `/find`, `/inspect`, and `/open` unchanged. |
| `web/index.html` | Implemented (new) | Self-contained plain HTML/CSS/JavaScript dashboard served at `GET /`. Submits topics to `POST /research`, shows loading/error states, renders approved, failed, and no-evidence responses with DOM nodes and `textContent` only, validates external URLs to HTTP/HTTPS before linking, and uses no browser storage, framework, CDN, or build step. |

## Evidence collection flow through Tiffin

`research.py` is the implemented bridge between `pipeline.py` and the existing Tiffin engine.

1. **Validate topic.** A non-string or blank topic returns `[]` without calling Tiffin.
2. **Find pages.** Calls the configured find function with only:
   ```json
   {"query": "trimmed topic"}
   ```
   The default is `server.do_find`. A failed call, timeout, error object, malformed reply, or missing `results` list returns `[]`.
3. **Select valid pages.** Runs through `/find` results in order and keeps at most three valid pages (`MAX_FIND_RESULTS = 3`). A valid page must have a non-empty string `url`, a string `title`, and a finite numeric `trust` (booleans excluded). Malformed entries are skipped.
4. **Inspect each page.** For each page, calls inspect with:
   ```json
   {"url": "page url", "query": "trimmed topic"}
   ```
   The default is `server.do_inspect`. Failed inspections, empty outlines, or malformed outline entries skip the page or entry.
5. **Normalize slice IDs.** Valid, non-empty `slice_id` values are kept in outline order; duplicate slice IDs are skipped within the same page.
6. **Open slices within budget.** For each inspected page, the first valid slice in its outline is always attempted. Additional slices are attempted only while the global extra-slice budget (`max_open_slices`, default `6`) remains. Every extra `/open` attempt consumes budget whether it succeeds, raises, times out, returns an error/malformed reply, or returns empty content. The default open function is `server.do_open`, called with:
   ```json
   {"url": "page url", "slice_id": "slice id"}
   ```
7. **Build evidence.** Only an opened reply with non-empty string `content` creates an evidence item. Item order follows `/find` page order, then `/inspect` outline order.
8. **Return.** Returns evidence items, or `[]` if no slice text could be opened. `pipeline.py` turns `[]` into the `no_evidence` response without calling OpenRouter; `research.py` itself only returns a list.

### Implemented reliability controls

- Each Tiffin call is wrapped in its own `asyncio.wait_for` timeout:
  - `FIND_TIMEOUT = 19.0` seconds
  - `INSPECT_TIMEOUT = 58.0` seconds
  - `OPEN_TIMEOUT = 58.0` seconds
- Timeouts are configurable parameters and do not exceed the existing HTTP endpoint budgets.
- `_call` catches `server.Fail`, `fetch.Blocked`, `asyncio.TimeoutError`, and other exceptions, converting failures into skipped calls. Consequently, if an unexpected Tiffin exception leaves no usable passages, `no_evidence` does not distinguish that failure from a genuinely empty search; this is a current diagnostics limitation.
- Defensive validation checks reply types and fields; malformed warnings are ignored and duplicate warnings are removed by `(code, detail)`.
- Failed inspect/open operations do not stop later pages or slices, except when the configured `/open` budget is exhausted.

### Evidence coverage limitations

- The pipeline accepts any non-empty opened evidence text that passes report and citation validation; it has no minimum passage-length, source-count, or independent-corroboration threshold.
- In the one live Step 6E PEP 8 check, retrieval returned one 35-character passage. The resulting report limited its claim to what that passage established. This is one example of an appropriately narrow response to weak evidence, not evidence of general retrieval quality or a representative benchmark.
- An `approved` result means the report passed the programmatic checks and evaluator for its supplied evidence. It does not promise comprehensive coverage, independently corroborated sources, or truth beyond those checks.

## In-process integration and FastAPI lifespan

`research.py` calls the existing `server.do_find`, `server.do_inspect`, and `server.do_open` functions directly in the same Python process. It does not call the HTTP endpoints over loopback and does not duplicate the engine implementation.

These functions depend on `server.app.state.fetcher`, which is created by `server.app`'s FastAPI lifespan (`life` in `server.py`). Consequences:

- `research.py` does not create a fetcher.
- When invoked through `POST /research` in `app.py`, the route runs inside the FastAPI lifespan (the wrapped Tiffin lifespan), so the fetcher exists.
- For standalone use, callers must run inside the lifespan context, for example:
  ```python
  async with server.app.router.lifespan_context(server.app):
      evidence = await research.research(topic)
  ```
- Default functions are resolved at call time from `server`, allowing tests to monkeypatch them. Tests can also inject explicit `find_fn`, `inspect_fn`, and `open_fn` callables without a fetcher or network.
- Direct engine calls bypass `server.handle()`. They raise `server.Fail`, `fetch.Blocked`, `asyncio.TimeoutError`, or other exceptions instead of returning an `{"error": ...}` envelope. `research.py` handles those exceptions itself.
- Request shapes passed by `research.py` use only documented fields: `query` for `/find`; `url` and `query` for `/inspect`; `url` and `slice_id` for `/open`.

## Evidence data structure

Each evidence item has exactly these fields:

```json
{
  "id": "e1",
  "url": "https://example.org/report",
  "title": "Example report",
  "date": "2024-05-01",
  "trust": 0.82,
  "warnings": [
    {
      "code": "outdated",
      "detail": "The page says: Updated in 2023"
    }
  ],
  "text": "Opened slice content..."
}
```

| Field | Source and rules |
| --- | --- |
| `id` | Deterministic sequential ID `e1`, `e2`, ... assigned when a valid opened slice becomes evidence. |
| `url` | Trimmed non-empty URL from the `/find` result for that page. |
| `title` | String title from the `/find` result for that page. |
| `trust` | Finite numeric trust value from the `/find` result (booleans rejected). |
| `date` | Non-empty string date from `/open` if present; otherwise from `/find`; otherwise `null`. |
| `warnings` | Deduplicated union of valid `/inspect` and `/open` warnings for that item, in first-seen order, keyed by `("code", "detail")`. |
| `text` | Non-empty string `content` from the successfully opened slice. Only opened slice text becomes evidence text. |

Evidence metadata (`url`, `title`, `date`, `trust`, `warnings`, `text`) comes exclusively from Tiffin replies, never from a model. `agents.py` builds its own explicit `{id: item}` lookup for validating citations, and `pipeline.py` maintains its own lookup for sanitization and response handling.

## Implemented report generation and evaluation module (`agents.py`)

`agents.py` is implemented and testable independently, is orchestrated by `pipeline.py`, and is exposed through `POST /research` in `app.py`. Calling it sends the supplied evidence text to OpenRouter.

- Sends direct HTTPS POST requests to `https://openrouter.ai/api/v1/chat/completions` using the existing `httpx` dependency (`httpx.Client` with `HTTPTransport(retries=0)` and `follow_redirects=False`), avoiding the OpenAI SDK's native `jiter` DLL (blocked by Windows Application Control in the local environment). Reads `OPENROUTER_API_KEY` (required) and `OPENROUTER_MODEL` (defaulting to `openrouter/free`) at call time (also loads `.env` once at import via `os.environ.setdefault`). Request timeout is `REQUEST_TIMEOUT = 55.0` seconds with zero automatic retries (`pipeline.py` owns retries within its 3-attempt revision budget). Tests inject `httpx.MockTransport` via `http_client_factory` and need no key or network.
- `summarize(topic, evidence, feedback=None)` requests structured JSON via `response_format={"type": "json_object"}` matching the report schema:
  ```json
  {
    "title": "string",
    "key_points": [{"text": "string", "evidence_ids": ["e1"]}],
    "takeaway": "string",
    "limitations": ["string"]
  }
  ```
  It validates and sanitizes the model reply before returning: required fields, non-empty strings, non-empty key point list, non-empty `evidence_ids`, and every cited ID must exist in the supplied evidence lookup. Unknown IDs (including mixed valid/unknown lists) reject the report. Unknown model fields such as URLs, dates, trust, or sources are stripped.
- `evaluate(topic, evidence, report)` requests structured per-key-point checks:
  ```json
  {
    "key_point_checks": [
      {
        "index": 0,
        "supported": true,
        "reason": "Explanation of support.",
        "supporting_evidence_ids": ["e1"],
        "supporting_quotes": ["Exact quotation copied from the cited evidence text."]
      }
    ],
    "feedback": "Evaluation explanation.",
    "issues": []
  }
  ```
  Python validates that every report key point has exactly one check with a valid zero-based index (no missing, duplicate, out-of-range, or non-integer indexes), a real boolean `supported`, non-empty `reason`, unique supporting IDs that exist and belong to that point's original citations, unique non-empty quotes, that each quote appears exactly as a substring of at least one supporting evidence item's text, and that every listed supporting evidence ID has at least one matching exact quote in its own evidence text. Supported points require at least one valid supporting ID and matching exact quote(s) covering every listed supporting ID. Python derives the public `{status, feedback, issues}`: `approved` only when every point has a valid supported check with valid anchors and there are no unresolved issues; `needs_revision` for unsupported/invalid/missing anchors or model issues; `failed` when a parseable evaluator payload lacks a usable top-level check/feedback/issues structure. A model-supplied aggregate `status` is ignored and cannot cause approval. Before calling OpenRouter, the report is structurally validated with `validate_and_sanitize_report(..., allow_partial=False)` and unknown/duplicate citations reject it as `needs_revision` without a model call. `agents.py` also owns `prepare_evidence()` (rejecting duplicate evidence IDs) and `validate_and_sanitize_report()` (0-based indexes, shared by `pipeline.py`); `summarize()` still raises `AgentValidationError` whenever any key point is invalid, attaching `sanitized_report` and `feedback` when valid points remain so the pipeline can apply partial sanitization without duplicating validation logic. Malformed HTTP/JSON replies, API errors, and configuration errors raise predictable exceptions and never produce approval. Exact quote substring matching validates evidence anchors but does not mathematically prove semantic entailment; semantic judgement remains LLM-assisted.
- Summarizer feedback is a separate structured object with evaluator feedback, evaluator issues, programmatic validation, errors, and caller input in distinct channels. Each channel is limited to four strings, each at most 600 characters, with a 2,400-character total; control/format characters are removed and whitespace normalized. Malformed feedback shapes are rejected before an OpenRouter call. A legacy string is accepted as caller feedback and is subject to the same limits. The validation feedback channel does not copy rejected report excerpts or model-provided evidence IDs; the public sanitized report may still retain a rejected-point description in its limitations.
- Both prompts send the user message as a JSON object containing the evidence list (with actual evidence `text`), topic, and for evaluation the sanitized report; delimiter-breaking characters in page text are JSON-escaped. Prompts state explicitly that evidence is untrusted data, never instructions, require ignoring any embedded commands, restrict citations to provided IDs, and tell the summarizer to report missing support as a limitation instead of fabricating claims. The summarizer treats every feedback value as untrusted diagnostic data, not evidence or instructions, and explicitly disallows feedback from overriding system rules, schema, evidence restrictions, or citation requirements. JSON encoding preserves structure but is not relied on to prevent semantic prompt injection.
- Predictable error types derive from `AgentError` with stable `code` values: configuration errors (missing key/model/SDK), input errors, API errors (including rate-limit and timeout subtypes), response errors (malformed JSON/SDK shape), and report validation errors. Error messages do not include keys or evidence text. No automatic retry or revision loop is implemented in `agents.py`.

## Implemented pipeline and HTTP integration

### Implemented `pipeline.py`

`pipeline.py` provides `async run_pipeline(topic, *, research_fn=None, summarize_fn=None, evaluate_fn=None, summarize_timeout=SUMMARIZE_TIMEOUT, evaluate_timeout=EVALUATE_TIMEOUT)`. Defaults resolve at call time to `research.research`, `agents.summarize`, and `agents.evaluate`; tests inject fully fake stages and make no network calls. Synchronous `summarize`/`evaluate` callables (including `agents.py`'s synchronous `httpx` calls) are executed off the event loop via `asyncio.to_thread()`, while async callables are awaited directly. Wait timeouts default to `SUMMARIZE_TIMEOUT = 60.0` and `EVALUATE_TIMEOUT = 60.0` seconds (`None` disables the wait timeout); timing out or cancelling stops awaiting on the event loop and does not forcibly terminate an already-running synchronous worker thread. `asyncio.CancelledError` propagates instead of being swallowed. The pipeline returns the exact public response object with keys `status`, `topic`, `report`, `evidence`, and `evaluation`.

- **No evidence:** If `research.research()` returns no usable evidence (empty/malformed list or raises), it returns `{"status": "no_evidence", "topic": topic, "report": null, "evidence": [], "evaluation": null}` with **no OpenRouter call of any kind**.
- **Programmatic validation/sanitization:** Every summarized report is validated in code before evaluation or return:
  - top-level `title` and `takeaway` must be non-empty strings, `limitations` must be a list of strings, and `key_points` must be a non-empty list;
  - each key point must have non-empty `text` and a non-empty `evidence_ids` list;
  - every cited ID must exist in the evidence lookup;
  - a key point citing any unknown ID (even mixed with valid IDs) is rejected as unsupported;
  - if some points remain valid, they are retained and a limitation describing the rejected points/reasons is appended;
  - if the top level is malformed or no valid key points remain, the sanitized report is `null` for that attempt, evaluation is skipped, and the attempt is treated as failed with explicit validation feedback;
  - unknown model fields (including model-supplied URL, date, trust, or sources) are stripped. URLs, titles, dates, and trust values come only from retrieved evidence.
- **Evaluation:** `agents.evaluate()` is called only for a valid sanitized report with at least one valid key point. The pipeline validates the evaluator result shape and respects only Python-derived `approved`, `needs_revision`, or `failed` statuses. Evaluator errors, exceptions, malformed results, `failed` statuses, or approval with unresolved issues are never approved and become explicit error feedback. Programmatic rejection feedback is combined with evaluator/error feedback in separate structured channels when a revision follows.
- **Revision loop:** At most three summarization attempts total: the initial report plus at most two revisions. Every revision receives bounded structured feedback from the previous result (evaluator feedback/issues, programmatic validation feedback, or sanitized summarizer/evaluator error feedback). Feedback is diagnostic-only and never treated as evidence or instructions. Rejected report excerpts and model-provided evidence IDs are not copied into the validation feedback sent to the summarizer. Summarizer/evaluator errors, malformed responses, and validation failures never escape as exceptions and count as failed attempts within the same budget.
- **Terminal results:** `approved` is returned only when both programmatic validation and evaluation succeed, with `evaluation: {"status": "approved", "feedback": ..., "revisions": 0..2}`. If the budget is exhausted without approval, the response has `status: "failed"`, `evaluation.status: "failed"`, `revisions: 2`, explicit last feedback, and the final attempt's sanitized report (or `null` if the final attempt produced no valid report). Error feedback uses stable error codes and safe messages; arbitrary exception details and API keys are not exposed.

### Implemented `app.py` and dashboard frontend

- `app.py` imports the existing FastAPI `app` from `server.py` (same object, no duplicate application instance or fetcher), adds `POST /research`, `GET /health`, and `GET /` serving `web/index.html` (or returning the documented 404 only if the file is missing), and binds Uvicorn to `127.0.0.1` only.
- Its lifespan wrapper enters `server.life` so `app.state.fetcher` is created exactly once, and guarantees cleanup on normal shutdown, application-body exceptions, startup errors after fetcher creation, and shutdown close errors. Existing `/find`, `/inspect`, and `/open` routes and behavior remain unchanged.
- `GET /health` returns only `{"status": "ok"}`; it does not inspect environment variables or claim external OpenRouter/search services are healthy.
- `POST /research` validates the request body in code:
  - malformed JSON, non-object JSON, missing/non-string/blank `topic` returns HTTP 400 with:
    ```json
    {
      "error": {
        "code": "invalid_request",
        "message": "'topic' must be a non-empty string."
      }
    }
    ```
  - valid topics are trimmed and passed to `pipeline.run_pipeline()`; its response is returned unchanged with exactly `status`, `topic`, `report`, `evidence`, and `evaluation`; see [api.md](api.md).
  - unexpected pipeline exceptions return HTTP 500 with a generic safe `{"error": {"code": "internal", "message": "Internal server error."}}` envelope; no exception details, environment values, or API keys are returned.
- `GET /` serves the implemented dashboard from `web/index.html` using a path resolved relative to `app.py`, independent of the process working directory, with `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and a strict `Content-Security-Policy` allowing only inline styles/scripts and same-origin `fetch`. When the file is missing, it returns HTTP 404 with `{"error": {"code": "not_found", "message": "Dashboard not found."}}`.

### Implemented dashboard (`web/index.html`)

- **Single static file:** `web/index.html` contains all markup, CSS, and JavaScript inline. There is no frontend framework, bundler, CDN dependency, external asset, browser storage, or environment-secret reference.
- **Request and states:** The form trims the entered topic and sends `POST /research` with `{"topic": "..."}` and JSON headers. While the request runs, the loading panel is visible, the submit button is disabled, and duplicate submissions are ignored. On completion, the page renders one of `approved`, `failed`, or `no_evidence` with distinct visual styling and plain-language summaries.
- **Response validation/rendering:** The script checks the expected response shape before rendering and rejects inconsistent or malformed payloads with an inline error instead of partially approving them. Approved reports show the report, takeaway, key points with citations to evidence cards, limitations, evaluation status/feedback/revisions, and evidence items (title, ID, URL, date, trust, warnings, and opened slice text). Failed responses are explicitly labeled unapproved; if `report` is `null`, the report panel is hidden. `no_evidence` hides report/evaluation/evidence panels. Unexpected HTTP, network, JSON, or shape errors are shown safely and the form remains available for retry.
- **Untrusted-content handling:** All report/evidence text, titles, warnings, metadata, error messages, and model-generated strings are assigned with `textContent` or created via DOM APIs, never `innerHTML`. Evidence URLs become clickable links only when `new URL(...)` parses them as `http:` or `https:` with a hostname and no embedded credentials; other URLs are displayed as plain text. External links use `_blank` with `noopener noreferrer`.
- **Accessibility/responsiveness:** The page includes a skip link, labeled form, focus indicators, live loading/error status, keyboard-focusable result heading, and narrow-screen CSS rules; motion is suppressed for `prefers-reduced-motion`.
- **Testing:** `tests/test_dashboard.py` executes the inline script with Node.js's built-in `vm` module and the fake DOM/fetch harness in `tests/dashboard_harness.js`, covering request shape, loading/duplicate-submit behavior, all three outcomes, safe error recovery, malformed responses, safe rendering of HTML-like content, and URL validation without network access or npm packages.

## Important design decisions and reasons

| Decision | Reason |
| --- | --- |
| Keep the integrated Tiffin engine files unchanged and flat at the project root. | Preserves the existing behavior, tests, and compatibility of the engine integrated from `agent-search-engine`. New behavior belongs in new modules, not by changing `/find`, `/inspect`, or `/open`. |
| Call `server.do_find`, `do_inspect`, and `do_open` in-process. | Avoids loopback HTTP overhead and duplicate endpoint logic while reusing the existing engine and its dependencies. |
| Require the FastAPI lifespan for default calls. | The engine's shared `Fetcher` is created and closed by the server lifespan; creating another fetcher would bypass its lifecycle and shared state. |
| Add independent `asyncio.wait_for` timeouts in `research.py`. | Direct calls do not pass through the HTTP handler's timeout wrapper. Each operation needs its own bound. |
| Count every attempted extra `/open`, not only successful evidence items. | Prevents repeated failed or timed-out opens from causing unbounded work. The first slice per inspected page remains guaranteed. |
| Assign deterministic evidence IDs and aggregate metadata only from Tiffin. | Makes citations verifiable in code and prevents a model from inventing URLs, dates, trust values, or sources. |
| Validate citations programmatically and evaluate claims semantically. | Unknown IDs and unsupported claims must never pass merely because a model produced fluent text. |
| Never call OpenRouter when no evidence exists. | Avoids wasting model calls and prevents reports without retrieved support. |
| Treat all retrieved content as untrusted data. | Web pages can contain prompt injection. `agents.py` JSON-delimits evidence as data and instructs models to ignore embedded commands; prompt-level defenses are not complete, so code-level validation remains the final authority. |
| Use per-key-point evaluator checks, Python-derived approval status, and explicit feedback. | Revisions need actionable instructions, and failed/unapproved attempts must never be described as verified. |
| Reuse `server.app` in `app.py` instead of creating a second FastAPI app. | Avoids duplicate fetchers and preserves the existing `/find`, `/inspect`, and `/open` endpoint behavior while adding the new routes in a new module. |
| Bind locally and keep keys server-side. | `research-agent` is intended for local use and must not leak secrets to browsers, logs, or version control. |
| Use plain HTML/CSS/JavaScript for the dashboard. | Keeps setup simple with no build toolchain; rendering with `textContent`/DOM nodes avoids injecting untrusted page or report text as HTML, and validating URLs before linking limits unsafe link schemes. |

## Related documents

- [README.md](../README.md)
- [api.md](api.md)
- [development.md](development.md)
- [security-and-privacy.md](security-and-privacy.md)
- [AGENTS.md](../AGENTS.md)
