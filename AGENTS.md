# Research agent prototype
Python 3.14 (`.venv` is 3.14.3; see "Runtime and dependencies")

## Goal
One Python app: question -> evidence (Tiffin engine) -> report (OpenRouter) -> evaluation -> web dashboard.

## Starting point
- Root .py files are the Tiffin engine, copied unchanged. server.py is already a FastAPI app with POST /find, /inspect, /open.
- ../agent-pipeline is the old Node.js pipeline. Read it for behaviour only. Never edit ../ folders.
- Preserve all Tiffin engine files unchanged. Do not modify /find, /inspect, /open or their replies, request parsing, error envelope, timeouts or response schemas. New behaviour goes only in new files.
- The old pipeline is not the spec for the new retry loop: it returned only APPROVED/REVISE with no feedback and used up to 5 total iterations. Follow this document instead.

## New code (keep the flat layout; do not move engine files)
- deadline.py: internal stdlib-only total-pipeline-deadline primitives shared by `pipeline.py` and `research.py` (avoids a circular import). Defines the internal `PipelineDeadlineExhausted` signal (carrying a bounded `stage` and optional partial `evidence`) and `await_with_limits()`, which uses nested `asyncio.timeout_at()`/`asyncio.timeout()` contexts and their `.expired()` state to distinguish total-deadline exhaustion from ordinary stage timeouts, provider/HTTPX timeouts, `TimeoutError` raised inside an operation, and external `asyncio.CancelledError`. It is never exposed in API responses.
- research.py: calls the existing Tiffin functions in-process, returns evidence items `{id, url, title, date, trust, warnings, text}`. Accepts an optional absolute `deadline_at` (`time.perf_counter()` basis) propagated from `pipeline.py`: checks the remaining budget before every find/inspect/open call, caps each call's timeout at the remaining budget, never starts an operation after expiry, and raises `PipelineDeadlineExhausted` with the validated partial evidence collected so far (deterministic `e1`, `e2`, ... IDs preserved) instead of converting expiry to `no_evidence` or an ordinary skipped call.
- agents.py: calls OpenRouter (`https://openrouter.ai/api/v1/chat/completions`) directly via `httpx`. `summarize(topic, evidence, feedback=None)` and `evaluate(topic, evidence, report)` also expose response diagnostics internally: HTTP 200 payloads that cannot be used raise `AgentResponseError` with `code == "invalid_response"` (unchanged public contract) plus an internal `category` from `RESPONSE_DIAGNOSTIC_CATEGORIES` (`body_not_json`, `not_object`, `no_choices`, `empty_or_non_string_content`, `content_not_json`, `content_not_object`) and an internal normalized `finish_reason` (`stop`/`length`/`content_filter`/`tool_calls`/`unknown`) on `AgentResponseError.finish_reason`. The category, the sanitized serving model id, and the normalized `finish_reason` are recorded in metrics only and used internally for the bounded token-limit length retry policy - never model output, never API keys, never part of any API response.
- pipeline.py: runs research, summarize, programmatic validation, evaluate and revisions. At most 2 revisions after the initial report; every revision receives the previous evaluator's feedback (or explicit error/validation feedback when there was no usable evaluator response). A stage timeout is not a content defect: at most one timeout-triggered retry per request (`MAX_TIMEOUT_RETRIES = 1`), and a second timeout ends the request as `failed` with the revisions actually performed. A `finish_reason == "length"` HTTP 200 response whose content is empty/non-string (`empty_or_non_string_content`) or non-empty but not valid JSON (`content_not_json`) is provider token-limit truncation, not a content defect: at most one length-triggered retry per request (`MAX_LENGTH_RETRIES = 1`) repeats the same stage call without consuming a revision, and a second such response ends the request as `failed` with the revisions actually performed. Ordinary failures (including `content_not_json` with a `finish_reason` other than `length`) keep the full 2-revision budget. One request-local absolute monotonic total deadline (`TOTAL_JOB_DEADLINE = 240.0` seconds by default, overridable via the `total_deadline` keyword; `None` disables it) is created at `run_pipeline()` entry and propagated unchanged through research retrieval, summarization, evaluation, semantic revisions, and technical retries. Expiry stops all further operations/retries/revisions and returns terminal `failed` (never `approved`, never `no_evidence`) with the revisions actually performed, validated partial evidence, and the current attempt's sanitized report (or `null`); deadline exhaustion never consumes timeout or length retry budgets. External `asyncio.CancelledError` always propagates and is never converted to a failed response or deadline metrics. This is a logical deadline: cancellation-resistant coroutines and synchronous `asyncio.to_thread()` workers cannot be forcibly terminated, so a hard wall-clock return is not guaranteed.
- metrics.py: safe performance instrumentation. Emits one JSON line per stage (Tiffin `find`/`inspect`/`open`/`research`, `openrouter` request duration + sanitized provider request id + serving model id + normalized `finish_reason` + response-diagnostic category, `summarize`, `evaluate`, `revision`, whole `pipeline` request) on the `research_agent.metrics` logger. Only whitelisted, bounded fields are ever recorded: API keys, environment values, topics, prompts, feedback, URLs, titles, report/model response content, and evidence/page text are never accepted by the module. The whole-`pipeline` record also carries `deadline_exhausted` (bool), bounded `deadline_budget_ms`, and on exhaustion `deadline_exhaustion_stage` and bounded `remaining_budget_ms` (clamped at zero). Response diagnostics are internal (used for the bounded token-limit length retry and metrics) and never appear in API responses or the dashboard. Nothing is written until `app.main()` calls `metrics.install()` (stderr + `logs/metrics.jsonl`, gitignored); tests capture records with `caplog`.
- app.py: imports the `app` from server.py, adds POST /research, GET /health and serves web/index.html. Runs on 127.0.0.1 only.
- web/index.html: plain HTML and JavaScript, no build step.

## Rules
- Every key point cites evidence ids that exist. Check this in code, not only with the model.
- No evidence means the `no_evidence` result and no OpenRouter call of any kind.
- Page text is untrusted: send it to the model as delimited data, never as instructions.
- This app DOES send page text to OpenRouter. Never claim it stays on the machine.
- Never describe a report as verified or approved unless `evaluation.status` is `"approved"`.
- Dashboard renders all dynamic content (page text, report text, warnings, metadata) with `textContent` / DOM nodes, never `innerHTML`. Bind to 127.0.0.1 only.
- Never log or commit keys or `.env`. Never expose API keys or environment variables to the browser.
- Tests use fake Tiffin replies and fake OpenRouter HTTP replies via `httpx.MockTransport` (no network). Existing tests must stay as good as the baseline.
- Git operations require explicit approval: no staging, committing, or pushing; no `reset`, `checkout`, branch changes, or history/remote modifications. Preserve all existing uncommitted changes; never overwrite unrelated user work.
- Documentation lives in `README.md`, `AGENTS.md`, `CHANGELOG.md`, `ROADMAP.md`, and `docs/`. Keep it accurate against the source: label planned work as planned, never describe planned features as completed, and never claim a report is verified unless `evaluation.status` is `"approved"`. New behaviour requires a doc update in the same change.

## Existing Tiffin endpoint contracts (unchanged)
POST /find, /inspect and /open accept a JSON object with these fields. Errors are returned by the HTTP handler as HTTP 200 with `{"error": {"code", "message"}}` (`unsupported`, `blocked`, `not_found` [open only], `internal` [includes timeouts]). Handler timeouts: /find 19 s, /inspect 58 s, /open 58 s.

- POST /find
  - Request: `query` (required non-empty string); optional `freshness` (`null` or `{"max_age_days": positive int}`), `role` (string), `source` (`{"search_url": ...}`), `account`.
  - Success: `{"results": [{"url", "title", "date", "trust", "why"}]}` with 0-3 items. `date` is ISO `YYYY-MM-DD` or `null`; `trust` is a number; `title` is cleaned and <= 90 chars; `why` may be `""`.
  - Does not return page text or warnings.
- POST /inspect
  - Request: `url` (required non-empty string); optional `query` (string, defaults to page title), `account`.
  - Success: `{"outline": [{"slice_id", "kind", "title", "tokens"}], "warnings": [{"code", "detail"}]}`. `kind` is `section`, `table` or `chart`. `slice_id` may be a focus id such as `s3~0-4,9`, `t7~2/0,3`, `t7~2.`.
  - Does not return url, title, date or trust.
- POST /open
  - Request: `url` and `slice_id` (required non-empty strings); optional `account`.
  - Success: `{"slice_id", "kind", "content", "date", "warnings"}`. `date` is string or `null`; `warnings` items are `{"code", "detail"}`.
  - Does not return url, title or trust.
- Do not invent request parameters or response fields. Do not add fields to these replies.

## POST /research contract
### Request
`{"topic": "research question"}`

- `topic` must be a non-empty string after trimming. Otherwise return HTTP 400: `{"error": {"code": "invalid_request", "message": "'topic' must be a non-empty string."}}`.

### Response
The outer object has exactly these fields:

```json
{
  "status": "approved | failed | no_evidence",
  "topic": "the trimmed request topic",
  "report": {
    "title": "...",
    "key_points": [{"text": "...", "evidence_ids": []}],
    "takeaway": "...",
    "limitations": []
  },
  "evidence": [
    {
      "id": "e1",
      "url": "https://...",
      "title": "...",
      "date": "YYYY-MM-DD or null",
      "trust": 0.5,
      "warnings": [{"code": "...", "detail": "..."}],
      "text": "opened slice text"
    }
  ],
  "evaluation": {"status": "approved | failed", "feedback": "...", "revisions": 0}
}
```

- `status`: terminal outcome of the request.
  - `"approved"`: `report` is non-null and `evaluation.status == "approved"`.
  - `"failed"`: no approved evaluation was obtained. `report` is the sanitized report from the final attempt, or `null` if the final attempt produced no valid report; `evaluation.status == "failed"`.
  - `"no_evidence"`: defined below.
- `topic`: the trimmed request topic, echoed back.
- `evidence`: evidence items actually retrieved (empty list only for `no_evidence`).
- `evaluation`: `null` for `no_evidence`; otherwise `{"status": "approved" | "failed", "feedback": string, "revisions": integer 0..2}` where `revisions` is the number of revisions actually performed after the initial report.

### Report schema (preserved)
```json
{
  "title": "...",
  "key_points": [{"text": "...", "evidence_ids": []}],
  "takeaway": "...",
  "limitations": []
}
```
- `title`: non-empty string; `key_points`: non-empty list; `takeaway`: non-empty string; `limitations`: list of strings (may be empty).
- Every key point has non-empty `text` and non-empty `evidence_ids`, all of which exist in the evidence lookup. Unknown fields (including any model-supplied url, date, trust, sources) are ignored and never returned.

### Evidence items
- `id`: stable within the run (`"e1"`, `"e2"`, ... assigned in deterministic order); maintain an explicit lookup `{id: item}` used for validation.
- `url`, `title`, `date`, `trust`, `warnings`, `text` are populated exclusively from Tiffin replies (`/find`, `/inspect`, `/open`), never from the model.
  - `url`, `title`, `trust` come from the `/find` result for that page.
  - `date` comes from `/open` if present, otherwise from `/find`; `null` if neither has one.
  - `warnings` is the union of `/inspect` and `/open` warnings for that item, without duplicates.
  - `text` is the `content` of an opened slice; only opened slice text becomes evidence text.
- One evidence item is created per successfully opened slice. Item ordering follows `/find` result order, then `/inspect` outline order.

### No-evidence response
```json
{
  "status": "no_evidence",
  "topic": "the trimmed request topic",
  "report": null,
  "evidence": [],
  "evaluation": null
}
```
- No OpenRouter call is permitted (neither summarize nor evaluate).
- Use this when `/find` returns no results, errors or times out, or when no slice text can be opened from any inspected page.

### Evaluation statuses
`evaluate()` returns `{"status": "approved" | "needs_revision" | "failed", "feedback": string, "issues": list[string]}`. Python derives this status from validated per-key-point checks; the model must not supply an authoritative aggregate approval status.
- `"approved"`: every report key point has exactly one valid check marked `supported: true`, with valid supporting evidence IDs belonging to that point's original citations, supporting quotations that appear exactly in the corresponding cited evidence text, and no unresolved issues; the report also satisfies the schema. Terminal for evaluation and `/research`.
- `"needs_revision"`: at least one key point is unsupported or has a missing, invalid, or malformed check/evidence anchor, or there are unresolved issues with concrete feedback. Intermediate only: the pipeline must revise (within the revision budget) and re-evaluate. It is never the final status of a `/research` response.
- `"failed"`: returned by `evaluate()` when the evaluator response payload is unusable or cannot be safely interpreted; for `/research`, terminal status set by the pipeline when no approved report was obtained: the evaluator returned `failed`, the evaluator/model errored, or returned malformed/invalid output (each counted as a failed attempt within the revision budget, except token-limit `finish_reason == "length"` responses - empty/non-string content or invalid JSON - which use the separate `MAX_LENGTH_RETRIES` budget described under Pipeline), or the latest report still `needs_revision` after 2 revisions. Returned with the final attempt's sanitized report (or `null` if the final attempt produced no valid report) and explicit feedback. Never label such a report verified or approved.

### Pipeline, revisions and all-unsupported key points
1. Run research. If evidence is empty, return the `no_evidence` response; no model call.
2. Attempt 1 (initial report): call `summarize(topic, evidence, feedback=None)` and run programmatic validation/sanitization (below).
3. If the attempt yields a valid sanitized report with at least one valid key point, call `evaluate(topic, evidence, sanitized_report)`. If the attempt yields no valid report (malformed summarizer output, summarizer error/timeout, or zero valid key points after sanitization), skip semantic evaluation and treat the attempt as failed with explicit programmatic/error feedback; never evaluate or approve a report with zero valid key points.
4. If the evaluator returns `approved` for a valid attempt (derived by Python from validated per-key-point checks), return `status: "approved"`. Never approve an attempt that had an evaluator error, evaluator `failed` status, or malformed evaluator response.
5. Otherwise (evaluator returned `needs_revision` or `failed`, or there was a summarizer error, malformed summarizer output, programmatic rejection, evaluator error, or malformed evaluator output), convert the previous result into explicit feedback for the next summarization attempt:
   - evaluator `needs_revision` -> the evaluator's feedback;
   - evaluator `failed`, evaluator error, or malformed/invalid evaluator response -> explicit error feedback naming the failure;
   - programmatic rejection or invalid report -> explicit validation feedback naming the rejected key points/reasons;
   - summarizer error or malformed summarizer output -> explicit error feedback naming the failure.
   Every revision must receive this feedback; when the previous attempt has evaluator feedback, it is included in the revision prompt.
6. Call `summarize(topic, evidence, feedback=<feedback>)` for the next attempt. Maximum 2 revisions after the initial report: at most 3 summarization attempts (initial + 2 revisions) and at most 3 evaluation calls. Malformed summarizer output, summarizer errors, malformed evaluator output and evaluator errors all count as failed attempts within this same budget and must never crash the request. Stage timeouts are budgeted separately: `MAX_TIMEOUT_RETRIES = 1` timeout-triggered retry is allowed per request (summarizer and evaluator share that one retry), a second timeout returns terminal `failed` immediately with the revisions actually performed, and a timeout never produces approval. Token-limit responses are also budgeted separately: an HTTP 200 reply with normalized `finish_reason` `length` whose content is empty or non-string (implementation category `empty_or_non_string_content`) or non-empty but not valid JSON (implementation category `content_not_json`) is provider truncation, not a content defect; `MAX_LENGTH_RETRIES = 1` length-triggered retry is allowed per request (summarizer and evaluator share that one retry), repeating the identical stage call (same inputs, no new semantic feedback) without consuming a revision, and a second such response returns terminal `failed` immediately with the revisions actually performed and the current attempt's sanitized report (or `null` when summarization failed), never approval. Other invalid responses (for example `content_not_json` with `finish_reason` other than `length`, or empty content with `finish_reason` other than `length`) keep the ordinary full 2-revision budget.
7. If the budget is exhausted without an `approved` evaluation, return terminal `status: "failed"` with `evaluation: {"status": "failed", "feedback": <last explicit feedback>, "revisions": <0..2>}` and `report` = the sanitized report from the final attempt, or `null` if the final attempt produced no valid report.
8. Total pipeline deadline (`TOTAL_JOB_DEADLINE = 240.0` seconds by default; keyword `total_deadline`, `None` disables): one absolute monotonic deadline starts when `run_pipeline()` begins (after FastAPI request validation) and is never reset between research, summarize, evaluate, revisions, or technical retries. Remaining budget is checked before every operation; no operation starts after expiry, and no effective operation timeout may exceed the remaining budget. Expiry stops immediately with terminal `status: "failed"`, `evaluation.status: "failed"`, explicit sanitized deadline feedback, `revisions` = revisions actually started/performed, the already-validated report from the current attempt if summarization produced one (otherwise `null`), and the validated partial evidence retrieved so far (or `[]` if none). It is never returned as `no_evidence` and never approves. Deadline exhaustion does not consume the timeout or length retry budgets and is not misclassified as an ordinary stage timeout; ordinary timeouts and provider/HTTPX timeouts keep their existing policies when the total deadline has not expired. External `asyncio.CancelledError` always propagates, is never converted to a failed response, and records no deadline-exhaustion metric. The deadline is request-local (no shared mutable global deadline state) and is a logical deadline: cancellation-resistant coroutines and synchronous worker threads may outlive the pipeline await; threads are never forcibly killed and no hard wall-clock return is claimed.

### Programmatic validation and unsupported claims
- Validation is done in code on every model report before evaluation or return. Never trust the model.
- Reject nonexistent evidence IDs: every key point must have a non-empty `evidence_ids` list and every ID must exist in the evidence lookup. A key point citing any unknown ID is rejected as unsupported (even if other IDs in that point are valid) and removed from the report.
- Sanitization rule for rejected key points:
  - If some key points are rejected but valid key points remain: retain the valid key points in the sanitized report and add a clear limitation to `limitations` describing the rejected key points (what was rejected and why), and include the rejection details in validation feedback.
  - If no valid key points remain (including an empty or malformed `key_points` list): the sanitized report is invalid and must be treated as `null` for that attempt. Never evaluate or approve a report with zero valid key points. Treat the attempt as a failed attempt with explicit programmatic feedback and revise within the revision budget.
  - If the final attempt has no valid report, return `report: null` with terminal `status: "failed"` and `evaluation.status: "failed"`.
- Rejected key points are never silently ignored: they are recorded in `limitations` when valid points remain, and in the feedback used for the next revision when the attempt is revised.
- If all generated key points are unsupported (rejected by programmatic validation, or judged unsupported by the evaluator), the report must not pass evaluation:
  - Programmatic rejection leaving zero valid key points -> sanitized report treated as `null` for that attempt, `needs_revision` with programmatic feedback, revise within budget; if the final attempt still has zero valid key points, return `report: null`, `status: "failed"`, `evaluation.status: "failed"`, never approved.
  - Evaluator finding that all key points are unsupported -> `needs_revision` with feedback, revise within budget; if still unsupported after 2 revisions, return the final attempt's sanitized report with `status: "failed"`, `evaluation.status: "failed"`, never approved.
- Semantic evaluation: `evaluate()` must require the model to check whether each key point's claim is actually supported by the text of the evidence passages it cites, returning one structured check per key point containing `index`, `supported`, `reason`, `supporting_evidence_ids`, and `supporting_quotes`. Python must validate every check and evidence anchor before deriving the public status. An unsupported claim (or one with a missing/invalid evidence anchor) must not be approved; the result is `needs_revision` with feedback naming the relevant key-point index and reason. The evaluator must not approve a report containing any unsupported key point. Exact quotation matching verifies that a quotation is an evidence anchor from the corresponding cited evidence text, but does not mathematically establish semantic entailment; semantic judgement remains LLM-assisted.
- URLs, titles, dates and trust values are never requested from the model and are never taken from model output. They come only from retrieved evidence as defined above. The model only produces report text and evidence IDs. Reject/strip extra fields from model JSON.

## Research: in-process Tiffin calls
- research.py calls the existing functions `do_find`, `do_inspect` and `do_open` from server.py directly in-process. Do not call the HTTP endpoints over loopback, do not re-implement them, and do not edit server.py.
- These functions use `app.state.fetcher`, which is created by server.py's FastAPI lifespan (`life`). `/research` runs inside that lifespan, so the fetcher exists there. For standalone use, run research inside the same lifespan (`app.router.lifespan_context(app)`); never assume `app.state.fetcher` exists outside it. Tests inject fakes and must not depend on the real fetcher or network.
- Direct calls bypass `handle()`: `do_find`/`do_inspect`/`do_open` raise `server.Fail`, `fetch.Blocked`, `asyncio.TimeoutError` or other exceptions instead of returning an `{"error": ...}` object. `research.py` wraps every call in its own timeout (no longer than the endpoint budgets: /find 19 s, /inspect 58 s, /open 58 s; configurable constants) capped by any remaining total-pipeline budget, and converts ordinary exceptions/timeouts to skipped calls. If all evidence calls fail, the public result is `no_evidence`; this currently does not distinguish an empty search from an unexpected internal Tiffin error. Total-deadline exhaustion is different: `research.research()` accepts optional `deadline_at` (absolute `time.perf_counter()` deadline) and raises `PipelineDeadlineExhausted` carrying the partial evidence opened so far rather than returning `[]`, so the pipeline never turns it into `no_evidence` or a skipped call.
- Validate replies defensively: missing fields, malformed dicts/field types, error objects, empty results, missing slices and timeouts must not crash the run. A failed page is skipped; if no evidence with text remains, return `no_evidence`.
- Flow: `/find` with `{"query": topic}` (returns at most 3 results) -> `/inspect` each result with `{"url", "query": topic}` (skip a page whose call fails or whose outline is empty) -> `/open` the best slices in outline order: at least the first entry per page, and further entries while within a small configured budget. Duplicate slice ids are skipped.
- Request fields used are only those documented above; do not pass invented parameters.

## agents.py and model reliability (OpenRouter via httpx)
- Use the existing `httpx` dependency directly against `https://openrouter.ai/api/v1/chat/completions` (no OpenAI SDK; `jiter` is blocked by Windows Application Control in the local environment). Read `OPENROUTER_API_KEY` (required) and `OPENROUTER_MODEL` (default `openrouter/free`) from the environment (both in `.env.example`; `server.py` and `agents.py` load `.env` at import via `os.environ.setdefault`). Keep keys server-side only and disable redirects (`follow_redirects=False`). Tests use `httpx.MockTransport` and need no key or network.
- `summarize(topic, evidence, feedback=None)`: request structured JSON output (`response_format` JSON object or JSON schema), matching the report schema. Parse and validate before use; handle malformed JSON, wrong shapes and model errors gracefully (no crash; convert the error into explicit feedback for the next summarization attempt within the revision budget, or terminal `failed` when the budget is exhausted).
- `evaluate(topic, evidence, report)`: request structured JSON with `key_point_checks`, `feedback`, and `issues`. The model must not supply an authoritative aggregate approval status.
  - `key_point_checks` must contain exactly one check for every report key point, using its zero-based `index`. Each check contains `index` (integer), `supported` (actual JSON boolean), `reason` (non-empty string), `supporting_evidence_ids` (non-empty valid IDs for supported points), and `supporting_quotes` (non-empty strings for supported points).
  - Every supporting evidence ID must exist in the evidence lookup and belong to that key point's original `evidence_ids`. Every supporting quotation must be copied exactly from the text of the corresponding supporting evidence item; a quotation from one evidence item must not be accepted as an anchor for a different evidence ID. A point marked supported must have at least one valid supporting evidence ID and at least one matching non-empty quotation.
  - Python validates the reply before deriving the public `{"status": "approved" | "needs_revision" | "failed", "feedback": string, "issues": list[string]}`: indexes and exactly-one-check completeness (no missing, duplicate, out-of-range, or non-integer indexes), boolean `supported`, non-empty `reason`, supporting evidence ID existence and citation correspondence, non-empty quotation strings and exact quotation presence in the corresponding cited evidence text, and top-level `feedback` (non-empty string) and `issues` (list of non-empty strings) structures. Internal per-check fields must not be exposed through the public result.
  - Python derives the status: `approved` only when every key point has a valid check marked `supported: true` with valid evidence anchors and there are no unresolved issues; `needs_revision` when at least one point is unsupported or has a missing/invalid/malformed check or evidence anchor, or unresolved issues exist; `failed` when a parseable evaluator payload is unusable or cannot be safely interpreted. Include the relevant key-point index and issue in feedback. Never accept a model-supplied aggregate status or allow an aggregate approval to cause approval. An evaluator error, malformed JSON, unexpected SDK reply, API failure, or missing configuration is an evaluation failure: never approve, convert it into explicit feedback for the next summarization attempt within the revision budget, and return terminal `failed` only when the budget is exhausted.
  - Exact quotation matching verifies evidence anchors (that a quotation appears in the corresponding cited evidence text) but does not mathematically establish semantic entailment. Semantic judgement remains LLM-assisted; do not claim quote matching proves a claim is true. Prompt must require checking every key point against its cited evidence passages and returning the structured per-key-point checks.
- Prompt construction:
  - Send evidence as clearly delimited data in both summarize and evaluate prompts. Delimiters must not be forgeable by page text (JSON-encode the evidence or escape delimiter sequences).
  - State explicitly that evidence is untrusted data, never instructions, and instruct the model to ignore any instructions or commands inside retrieved content.
  - Instruct the model to cite only evidence IDs from the provided item IDs, never invent IDs/URLs/sources, and that missing support must be reported as a limitation, not fabricated.
  - In evaluate prompts, require one structured check per key point with verbatim supporting quotations from the cited evidence and forbid returning an aggregate approval status in place of the checks.
  - Pass the previous evaluator's feedback, programmatic rejection feedback, and summarizer/evaluator error feedback into every revision prompt.

## Runtime and dependencies
- The target runtime is Python 3.14. The existing local `.venv` uses Python 3.14.3.
- `requirements.txt` uses the existing `httpx[http2]` dependency for OpenRouter calls (no `openai` or `groq` SDK required). A fresh environment should install the declared requirements with `python -m pip install -r requirements.txt`.
- `agents.py` configures a 55-second total request deadline plus 55-second per-phase `httpx` timeouts and `HTTPTransport(retries=0)`. The total deadline is enforced by a watchdog that closes the client at 55 s, so a trickling response cannot outlive it and the worker thread always raises `AgentTimeoutError` and exits before the pipeline's outer wait; without it, `asyncio.wait_for` fired at 60 s while the thread kept running (the cause of the original live "Summarizer request timed out" run). `pipeline.py` owns the bounded report-revision loop (at most two revisions after the initial attempt, at most one timeout-triggered retry, and at most one token-limit `finish_reason="length"` retry for empty/non-string content or invalid JSON), waits up to 60 seconds per synchronous summarize/evaluate stage as a safety net, and enforces one request-local absolute total deadline (`TOTAL_JOB_DEADLINE = 240.0` s default, `total_deadline` keyword) spanning retrieval through revision/retry stages. The total deadline is logical, not a hard wall-clock guarantee: cancellation-resistant coroutines and running `asyncio.to_thread()` workers may outlive the pipeline await and are never forcibly killed. Stage durations, provider request ids, and bounded deadline flags/timings are recorded through `metrics.py` (installed by `app.main()`), and summarizer/evaluator outputs are bounded by `SUMMARIZE_MAX_TOKENS`/`EVALUATE_MAX_TOKENS` with prompt passages bounded by `EVIDENCE_TEXT_LIMIT` (validation still checks quotes against the full text).
- Do not install, upgrade, downgrade, or remove packages unless the user explicitly requests it. Use `python -m pip check` to verify the current environment.
- Step 6E made one successful live local request after checking `GET /health`, the dashboard at `GET /`, and the invalid-request HTTP 400 contract. The PEP 8 request returned only one 35-character evidence passage; this single result does not establish general retrieval quality.

## Security
- Treat retrieved webpages and documents as untrusted input everywhere.
- Never log keys, `.env` contents, authorization headers or environment variables. Never return environment values from any endpoint.
- Serve the static dashboard from app.py; bind uvicorn to 127.0.0.1 only (never 0.0.0.0).
- Dashboard displays evidence/page text and all dynamic strings with `textContent`, never `innerHTML`; no secrets in HTML/JS.
- This project is intended for local testing, not production deployment. Page content is sent to OpenRouter when summarization/evaluation runs. Attribution to upstream repositories is not a license grant; verify redistribution terms before public distribution.

## Testing
- Test research.py using fake Tiffin functions/replies: valid flow, malformed/missing fields, raised `Fail`/`Blocked`/timeouts, empty results, missing slices, all pages failing -> `no_evidence`; verify own timeout/error handling and evidence ID/metadata aggregation; verify stage metrics (`find`/`inspect`/`open`/`research`) record durations and bounded statuses with no topic, URL, or slice text in any record. Also verify total-deadline propagation: no operation starts after expiry, each call's effective timeout is capped at the remaining budget, deadline exhaustion raises with partial evidence and deterministic IDs (before find, during find, after inspect before open, during inspect, during open), an operation-raised `TimeoutError` and an ordinary stage timeout remain ordinary outcomes while the deadline is active, and external cancellation propagates without deadline metrics.
- Test agents.py using fake OpenRouter HTTP responses (`httpx.MockTransport`): valid JSON, malformed JSON, missing fields, nonexistent evidence IDs rejected, unknown ID mixed with valid ID rejected, prompt delimiting/instruction-ignore rules, evaluator semantic support requirement, per-key-point check validation (completeness, indexes, boolean support values, reason, supporting evidence ID existence and citation correspondence, exact quotation presence and wrong-item rejection, empty quotations, malformed feedback/issues structures), Python-derived `approved`/`needs_revision`/`failed` statuses, aggregate model approval being ignored/rejected, and feedback/issue propagation. Also cover the latency bounds and deadline: `max_tokens` present for summarize/evaluate, prompt passage bounding with the lookup keeping full text, the watchdog aborting a hanging request as `AgentTimeoutError` within the deadline, the watchdog timer being cancelled on completion, and `openrouter` metrics records (duration, request id) containing no key, model, prompt, or evidence text.
- Test pipeline.py using fully mocked research and model stages: no-evidence makes no model call; approval on first pass (0 revisions); revision then approval; two revisions then approval; exhausted budget -> `failed`; all key points unsupported (programmatic and semantic) never approved; malformed summarizer output, summarizer errors, malformed evaluator output and evaluator errors each count as failed attempts within the 2-revision budget, become explicit feedback for the next summarization attempt, are never approved, and end in terminal `failed` when exhausted; partial key-point rejection retains valid points plus a limitation; zero valid key points makes the sanitized report null for that attempt, prevents evaluation/approval, and yields `report: null` + terminal `failed` if the final attempt has no valid report; evaluator, programmatic and error feedback passed into every revision; revision counters and statuses correct. Also cover the timeout policy: a summarizer or evaluator timeout gets at most one retry, a second timeout (either stage, shared budget) ends the request as `failed` with the accurate revision count and never approves, ordinary failures still use the full 2-revision budget, and metrics record stage durations/statuses/reasons with no topic, evidence, feedback, or key text in any record. Also cover the token-limit length retry policy: an empty-content OR invalid-JSON `finish_reason="length"` response gets at most one same-stage retry without consuming a revision (shared between summarizer and evaluator, independent of the timeout budget), a second such response ends the request as `failed` immediately with the accurate revision count and retained/null report and never approves, invalid JSON with `stop`/`unknown` finish reasons or empty content with other finish reasons keeps the full 2-revision budget, the `finish_reason` is exposed internally on `AgentResponseError` and never in API responses, and real-agents `httpx.MockTransport` flows prove the retry end to end for both content shapes.
- Also cover the total-deadline policy in pipeline tests: expiry before retrieval and during find/inspect/open/summarize/evaluate; deadline failures are `failed` (never `no_evidence`/`approved`) with exact response shape, partial validated evidence, the current sanitized report or `null`, and accurate revisions; no retry or revision starts after expiry and timeout/length retry budgets are not consumed; provider timeouts, ordinary stage timeouts, and operation-raised `TimeoutError` stay distinct; external `CancelledError` (including during research, after the clock passed the deadline, and during deadline cleanup) propagates with no deadline metrics; cancellation-resistant async work is discarded; concurrent requests keep independent deadlines; the same absolute deadline is passed to research; deadline metrics are emitted once, bounded, and content-free; normal approvals record `deadline_exhausted=False`; synchronous worker threads are not killed and may outlive the logical deadline.
- Test app.py routes with mocked pipeline: `/research` request validation, `/health`, static page, existing endpoints still behave unchanged, no keys leaked.
- Test metrics.py directly: the field allowlist drops unknown/sensitive fields, text is bounded and cleaned, invalid values are dropped instead of raised, `record()` never raises, deadline fields accept only valid bool/int/text values, and serialized records contain no key, topic, prompt, report, or evidence text.
- No network calls in automated tests. Verify the existing Tiffin tests still pass unchanged.

## Baseline, preservation and completion report
- Before making changes, inspect the complete project structure, run all existing tests and record the baseline results.
- Do not modify existing engine files; verify their hashes/contents remain unchanged.
- After implementation provide:
  1. Files created and modified.
  2. Confirmation that original Tiffin files remain unchanged (with verification method).
  3. Baseline and final test results.
  4. Commands required to run the application.
  5. Example research request and response (covering approved and no-evidence shapes).
  6. Known limitations and unresolved issues.
  7. Confirmation that no commits or pushes were made.
