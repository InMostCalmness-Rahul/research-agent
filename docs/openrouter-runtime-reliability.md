# OpenRouter runtime reliability — audit and implementation record

Status: Phases 1 (partly), 2A, and 2B are implemented; the remaining
proposals (transient-provider retries, model-level aggregation, adaptive
budgeting, routing policy) are planned and require explicit user approval.
The audit sections below are retained as design history, with their
implementation status updated.

## Context

This document audits the current OpenRouter integration in `research-agent`
and proposes a phased, read-only-first strategy for handling free-model
routing variability, latency, token-limit truncation, and generation failures
without weakening research quality, evidence validation, or report approval
requirements.

- Provider: OpenRouter, `https://openrouter.ai/api/v1/chat/completions`
- Configured model: `OPENROUTER_MODEL`, default `openrouter/free`
- API key: `OPENROUTER_API_KEY`
- Transport: direct `httpx` client, `HTTPTransport(retries=0)`, `follow_redirects=False`
- Hard per-request deadline: `REQUEST_TIMEOUT = 55.0` s (watchdog closes the client)
- Per-phase `httpx` timeouts: 55 s
- Stage waits in `pipeline.py`: `SUMMARIZE_TIMEOUT = EVALUATE_TIMEOUT = 60.0` s
- Total pipeline deadline: `TOTAL_JOB_DEADLINE = 240.0` s (request-local absolute monotonic deadline; keyword `total_deadline`, `None` disables)
- Token caps: `SUMMARIZE_MAX_TOKENS = 2048`, `EVALUATE_MAX_TOKENS = 4096`
- Prompt evidence passage bound: `EVIDENCE_TEXT_LIMIT = 4000` (full text kept for validation)
- Semantic revision budget: `MAX_REVISIONS = 2` (at most 3 summarizer + 3 evaluator attempts)
- Timeout retry budget: `MAX_TIMEOUT_RETRIES = 1`, shared across stages
- Token-limit length retry budget: `MAX_LENGTH_RETRIES = 1`, shared across stages, independent of timeouts
- Latest test status: **795 passed**; one live end-to-end OpenRouter run on 2026-12-31 ended `approved` (research question "What is an API?"); `pip check` clean; `git diff --check` clean

## 1. Current architecture findings

### Model identification

- Configured model id is read at call time from `OPENROUTER_MODEL` (default `openrouter/free`) via `agents._load_config()`.
- The actual serving model id is reported in the HTTP 200 response body field `model`. `agents._safe_model_id()` sanitizes it to at most 80 safe ASCII identifier characters (`alnum` plus `-_.:/`), drops empty/invalid values, and drops anything that echoes or contains the API key. It is recorded in metrics only, never validated against OpenRouter's model list, and never exposed through API responses or the dashboard.

### Latency measurement

- `agents._chat_json()` starts `time.perf_counter()` around the request and records `duration_ms` in the `openrouter` metrics record on exit.
- `pipeline.py` bounds each summarize/evaluate stage with its own timeout (`SUMMARIZE_TIMEOUT`/`EVALUATE_TIMEOUT`) and the shared total deadline via `deadline.await_with_limits()` (`asyncio.timeout_at()`/`asyncio.timeout()`), and records `duration_ms` per stage attempt via `metrics.py`.
- Whole-request duration is recorded by `_finish()` as a `pipeline` stage record, together with bounded deadline fields (`deadline_exhausted`, `deadline_budget_ms`, and on exhaustion `deadline_exhaustion_stage`/`remaining_budget_ms`).

### Token limits

- `max_tokens` is sent per stage: `SUMMARIZE_MAX_TOKENS = 2048` for summarize, `EVALUATE_MAX_TOKENS = 4096` for evaluate.
- These are runaway guards, not routine truncation budgets: normal outputs are expected well below them.
- Prompt passages are bounded at `EVIDENCE_TEXT_LIMIT = 4000` characters only for the model payload; the validation lookup always keeps full evidence text.

### Provider metadata exposure

- HTTP 200 responses carry `model` and `choices[0].finish_reason`; `finish_reason` is normalized to `stop`, `length`, `content_filter`, `tool_calls`, or `unknown` by `agents._response_finish_reason()` (anything else becomes `unknown`).
- Response headers `x-request-id` / `cf-ray` are sanitized as `request_id` for metrics.
- No token-usage or cost fields are reported in current metrics records.

### Technical-failure classification

- HTTP 200 payloads that cannot be used raise `AgentResponseError` (`code == "invalid_response"`) with an internal `category` from `RESPONSE_DIAGNOSTIC_CATEGORIES`: `body_not_json`, `not_object`, `no_choices`, `empty_or_non_string_content`, `content_not_json`, `content_not_object`.
- `agents._chat_json()` attaches normalized `finish_reason` to `AgentResponseError.finish_reason` after parsing the HTTP 200 envelope, including for `content_not_json`.
- `pipeline._is_length_truncation()` classifies `invalid_response` with `finish_reason == "length"` and category `empty_or_non_string_content` or `content_not_json` as token-limit truncation eligible for the separate `MAX_LENGTH_RETRIES` same-stage retry.
- Timeouts are classified via `pipeline._is_timeout_error()` (ordinary stage `TimeoutError` or `AgentError` with `code == "timeout"`).
- Total-deadline exhaustion is a separate internal signal (`deadline.PipelineDeadlineExhausted`) attributed with nested `asyncio.timeout_at()`/`asyncio.timeout()` `.expired()` state: it is distinct from ordinary stage timeouts, provider/HTTPX timeouts, `TimeoutError` raised inside an operation, and external `asyncio.CancelledError`. It is never returned as `no_evidence`/success and never consumes timeout or length retry budgets.
- Other failures use `_stage_status()` (timeout / error-code / generic `error`).

### Retry-budget interaction

- Semantic revisions: `MAX_REVISIONS = 2`, shared across summarize/evaluate attempts; every failed attempt counts.
- Timeout retries: `MAX_TIMEOUT_RETRIES = 1`, shared across stages; a second timeout ends the request as `failed` with the revisions actually performed.
- Length retries: `MAX_LENGTH_RETRIES = 1`, shared across stages; a second truncation ends the request as `failed`; technical retries do not consume revisions.
- Timeout and length budgets are independent of each other and of the semantic revision budget.
- Total deadline: one request-local absolute deadline (`TOTAL_JOB_DEADLINE = 240.0` s default) spans retrieval + all model attempts/retries/revisions; expiry stops immediately with terminal `failed`, never approves/no_evidence, and does not consume timeout/length retry budgets. Ordinary timeout/truncation policies are unchanged while the deadline is active.
- All invalid responses not matching the length classification keep the full revision budget.

### Metrics support for model-level reliability analysis

Each OpenRouter request emits an `openrouter` metrics record with: `duration_ms`, `action`, `status`, `http_status`, `request_id`, `model`, `finish_reason`, `reason` (category on failure), and `correlation_id`. Each stage attempt emits `summarize`/`evaluate` records with attempt number, `correlation_id`, `technical_retries`, and `status="deadline_exhausted"` on expiry. The whole request emits a `pipeline` record with status, revisions, `correlation_id`, `deadline_exhausted`, `deadline_budget_ms`, and on exhaustion `deadline_exhaustion_stage`/`remaining_budget_ms`.

This supports per-model calculation of: requests, outcomes, truncation signals (`finish_reason=length` + category), latency durations, technical retries per stage (via `length_retries`), semantic revisions per request, and final approval/failure rate. P95 latency requires post-processing since metrics emit per-record values only, not percentiles.

### Can metrics recording mask a model result or exception?

No — `metrics.record()` is defensive: it drops unknown fields, bounds text/ints, and swallows its own exceptions. It cannot mask stage exceptions or pipeline results. It is log-only (stderr plus optional `logs/metrics.jsonl`), installed by `app.main()`, and never appears in API responses or the dashboard.

### Concurrency / thread-safety

- `metrics.record()` has no shared mutable state beyond the logger; `install()`/`uninstall()` use a module-level `_installed` flag without locking (single-threaded installer pattern).
- `agents._TotalDeadline` uses a daemon `threading.Timer` per request.
- `pipeline.run_pipeline()` is async and processes one request at a time per callable; concurrent `/research` requests are handled by the event loop. No shared retry or deadline state exists across requests (`length_retries`/`timeout_retries` and the absolute job deadline are local to each `run_pipeline()` call).

### Total request/job deadline

- Per-request deadline: `REQUEST_TIMEOUT = 55.0` s per OpenRouter call via watchdog; pipeline stage waits are 60 s.
- One request-local absolute total pipeline deadline (`TOTAL_JOB_DEADLINE = 240.0` s default, `total_deadline` keyword, `None` disables) now spans research retrieval + multiple summarize/evaluate attempts + revisions + technical retries without being reset. Remaining budget is checked before every operation and effective timeouts are capped at it. On expiry no further operation/retry/revision starts and the request ends terminal `failed` with validated partial evidence, the current attempt's sanitized report (or `null`), accurate revisions, and explicit sanitized deadline feedback; it never approves and is never returned as `no_evidence`.
- Classification uses `deadline.await_with_limits()` with nested `asyncio.timeout_at()`/`asyncio.timeout()` `.expired()` attribution, so ordinary stage timeouts, provider/HTTPX timeouts, operation-raised `TimeoutError`, and external `asyncio.CancelledError` stay distinct. Cancellation always propagates and records no deadline metric. Late results from cancellation-resistant coroutines are discarded.
- The deadline is logical, not a hard wall-clock guarantee: cancellation-resistant coroutines and synchronous `asyncio.to_thread()` workers cannot be forcibly killed and may outlive the pipeline await. The 55-second HTTP watchdog remains secondary protection for OpenRouter calls.
- `research.research()` accepts the same absolute `deadline_at`; before each find/inspect/open call it checks remaining budget, caps that call's timeout, never starts an operation after expiry, and propagates validated partial evidence with deterministic `e1`, `e2`, ... IDs on expiry.
- The default 240 s was chosen from observed live metrics (slowest recorded whole-pipeline run ~132.6 s with research plus three slow free-model calls), leaving headroom for a legitimate multi-attempt run while bounding worst-case retries.

---

## 2. Confirmed root causes and unresolved hypotheses

### Confirmed

1. **Dynamic free-model routing causes truncation.** Live runs routed to different free models (for example `prime-intellect/intellect-4:free`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`, `nvidia/nemotron-3.5-super-vl:free`), some of which return HTTP 200 with empty or invalid-JSON content and `finish_reason=length`.
2. **Token-limit truncation previously burned semantic revisions.** Before the length retry, a `finish_reason=length` response consumed one of the two semantic revisions with only `evaluator_error` feedback, leaving fewer revision opportunities for genuinely unsupported claims.
3. **Non-empty invalid JSON with `finish_reason=length` was misclassified.** An earlier implementation only retried empty/non-string `length` responses; a retried truncated-JSON `content_not_json` response with `finish_reason=length` was treated as an ordinary summarizer error and consumed a semantic revision. This is fixed by `_is_length_truncation()` covering both `empty_or_non_string_content` and `content_not_json` when `finish_reason == "length"`.

### Unresolved hypotheses

- Whether repeat truncation on the same attempt stems from a specific routed model/provider versus generic free-tier capacity limits (metrics record `model`, but no per-model aggregation exists yet).
- Whether `content_filter` refusals are distinguishable from truncation in practice (both can surface as empty output; refusal text is deliberately never read).
- Whether the 55 s watchdog plus 60 s pipeline wait produces orphaned worker threads that survive cancellation (the watchdog closes the client so the worker raises `AgentTimeoutError`, but the thread's lifecycle after that is not instrumented).
- Whether historical model reliability would actually improve outcomes given `openrouter/free` routing instability.

---

## 3. Current observability gaps

Metrics can compute most Phase 3 desiderata only via post-processing of `logs/metrics.jsonl`:

| Desired metric | Current support | Gap |
|---|---|---|
| Requests per routed model | `model` field recorded on `openrouter` records | No aggregation; P95 not computed server-side |
| Success/failure rate per model | `status` + `model` recorded | No aggregation |
| Truncation rate per model | `finish_reason` + `reason` recorded | No aggregation |
| Average/median/P95 latency per model | `duration_ms` recorded per record | Percentiles require post-processing |
| Technical retries per stage | `technical_retries` field on `summarize`/`evaluate` records (bounded) | Supported in Phase 2A |
| Semantic revisions per request | `pipeline` record `revisions` field | Supported |
| Final approval/failure rate | `pipeline` record `status` | Supported |
| Overall pipeline duration | `pipeline` record `duration_ms` | Supported |
| Total job deadline consumption/exhaustion | `pipeline` record `deadline_exhausted`, `deadline_budget_ms`, and on exhaustion `deadline_exhaustion_stage`/`remaining_budget_ms` | Supported in Phase 2B |

Missing/not stored: refusal signal (a flag, not text), per-model aggregation and P95 latency (require post-processing of `logs/metrics.jsonl`).

Recommended missing metrics fields (all privacy-safe, bounded):
- `attempt` / `revision` already exist on stage records.
- `technical_retries` and `correlation_id` are recorded on stage records (Phase 2A implemented).
- Deadline fields are recorded on the `pipeline` record (Phase 2B implemented); stage records use `status="deadline_exhausted"` on expiry.
- Optional `http_status` is already present.

Nothing should store API keys, full prompts, evidence text, report content, or sensitive user content.

---

## 4. Recommended adaptive runtime architecture

Guiding principle: separate **technical generation failures** (A) from **semantic evaluation failures** (B), **provider availability failures** (C), and **overall job deadline exhaustion** (D). Do not conflate technical retries with semantic revisions.

### A. Technical generation failures
- Truncation (`finish_reason=length`, empty or invalid JSON) → bounded same-stage technical retry (`MAX_LENGTH_RETRIES`), already implemented.
- Timeouts → bounded same-stage retry (`MAX_TIMEOUT_RETRIES`), already implemented.
- Transient provider errors (HTTP 429/502/503/504) → currently treated as ordinary failures consuming the revision budget; candidate for a small bounded technical retry separate from revisions.

### B. Semantic evaluation failures
- Evaluator `needs_revision` / invalid report / unsupported key points → consume semantic revisions (already implemented, unchanged).
- Never allow technical retries to mask or substitute for semantic feedback.

### C. Provider availability failures
- Authentication, rate limit, model unavailable, context length, payment required → safe sanitized feedback, terminal `failed` without approval (already implemented via `_safe_agent_error_feedback`).
- No paid fallback (constraint 6).

### D. Overall job deadline exhaustion
- **Implemented (Phase 2B):** a bounded request-local absolute total job deadline (`TOTAL_JOB_DEADLINE = 240.0` s default) spans retrieval, all model stages, revisions, and technical retries. No operation starts after expiry and effective timeouts are capped at the remaining budget; expiry returns terminal `failed` with the revisions actually performed, validated partial evidence, and the current sanitized report (or `null`), never `approved`/`no_evidence`. It is a logical deadline; cancellation-resistant coroutines and synchronous worker threads are not forcibly killed.

### Adaptive request/token budgeting (future, after evidence)
- Track per-model reliability from metrics (truncation rate, failure rate, latency percentiles).
- Avoid repeated retries against demonstrably unreliable routes only after sufficient historical data; routing/model selection remains out of scope for this phase (constraint: no automatic model switching, no configured-model change).

All decisions must remain deterministic and auditable: bounded counters, explicit reasons in feedback, no randomness, no model output in feedback or metrics.

---

## 5. Proposed implementation phases

Priority order per the brief:

### Phase 1 — Reliability and failure classification (partly complete)
- **Done:** length retry covers `empty_or_non_string_content` and `content_not_json` with `finish_reason=length`; timeout retry independent; bounded `technical_retries` field on stage metrics records; bounded per-request `correlation_id` joining OpenRouter, stage, and pipeline records; no paid fallback; no configured-model change.
- **Proposed:** treat HTTP 429/502/503/504 as a small bounded technical retry separate from semantic revisions (requires user approval because it changes retry behaviour).
- Files: `pipeline.py`, `metrics.py`, `agents.py` (classification only), docs.
- Runtime behaviour: yes (new retry class); requires approval.

### Phase 2 — Safe total-job deadline management (Phase 2B implemented)
- **Done (Phase 2B):** bounded request-local absolute total deadline for the whole `/research` job spanning retrieval, summarization, evaluation, revisions, and technical retries; remaining-budget checks and timeout capping before every operation; stop starting new work on expiry; return terminal `failed` with validated partial evidence, current sanitized report (or `null`), revisions actually performed, and sanitized feedback; never approve and never return `no_evidence` on expiry; distinct timeout classification; external cancellation always propagates without deadline metrics; bounded deadline fields on the `pipeline` metrics record only. The deadline is logical (no unsafe thread killing; no hard wall-clock guarantee).
- Files: `pipeline.py`, `research.py`, `metrics.py`, new `deadline.py`, docs (no `app.py` or `agents.py` change was needed; `run_pipeline()` is invoked unchanged).
- Runtime behaviour: yes; implemented with user approval.

### Phase 3 — Model-level observability
- **Proposed:** aggregate `logs/metrics.jsonl` (or an in-process summary) for per-model requests, failure/truncation rates, and latency percentiles; keep privacy boundaries; no SQLite persistence in this phase (separate roadmap item).
- Files: `metrics.py`, new aggregation helper, docs.
- Runtime behaviour: no (observability only); may require approval for new metrics fields.

### Phase 4 — Adaptive request/token budgeting
- **Proposed:** use observed model reliability to bound retries/timeouts per stage (deterministic, evidence-based); no model switching.
- Files: `pipeline.py`, `metrics.py`, docs.
- Runtime behaviour: yes; requires approval and sufficient metrics evidence first.

### Phase 5 — Model selection and routing policy
- **Proposed:** only after sufficient historical model reliability evidence; out of scope now.
- Files: TBD.
- Requires explicit approval.

SQLite persistence remains a separate roadmap item (ROADMAP Phase 2: Persistent Analytics) and is not implemented here.

---

## 6. Implementation proposal per change

| # | File(s) | Current limitation | Proposed solution | Expected benefit | Risks | Runtime behaviour change | User approval |
|---|---------|-------------------|-------------------|------------------|-------|-------------------------|---------------|
| 1 | `pipeline.py`, `metrics.py` | No explicit technical-retry count; retries inferred from duplicate records | Added bounded `technical_retries` to stage records | Observable technical retries per stage | Minimal (new metrics field) | No | No (metrics only) |
| 2 | `pipeline.py`, `metrics.py` | `openrouter` and stage records joinable only by adjacent timestamps | Added bounded per-request `correlation_id` | Reliable per-request diagnostics | Minimal | No | No |
| 3 | `pipeline.py`, `agents.py` | HTTP 429/502/503/504 consume semantic revision budget | Small bounded technical retry for transient provider errors | Fewer spurious semantic revisions | Could mask provider issues if unbounded; keep bounded | Yes | Yes |
| 4 | `pipeline.py`, `research.py`, `deadline.py`, `metrics.py` | No total job deadline; slow routes could extend a request beyond 55 s | **Implemented (Phase 2B):** bounded request-local total `/research` deadline; stop and return `failed` on exhaustion with partial evidence/current report | Predictable request duration | Could abort legitimate slow runs; set generously (240 s) | Yes | Yes |
| 5 | `metrics.py` (new helper) | No per-model aggregation | Aggregate metrics records for per-model reliability | Data-driven adaptive budgeting later | None (observability) | No | No |
| 6 | `pipeline.py`, docs | Adaptive budgeting not evidenced | Deterministic adaptive retry/token bounds after Phase 3 evidence | Fewer retries against unreliable routes | Requires sufficient data; must stay deterministic | Yes | Yes |

No automatic model switching, no configured-model change, no reasoning-suppression parameters, no token-limit increases, no paid fallback.

---

## 7. Exact files changed

Implemented reliability phases:

- Phase 1: `agents.py`, `pipeline.py`, `metrics.py`, docs, tests (response diagnostics, `correlation_id`, `technical_retries`, length/timeout retry policies).
- Phase 2A: `pipeline.py`, `metrics.py`, docs, tests (`correlation_id`, bounded `technical_retries`).
- Phase 2B: new `deadline.py`; `pipeline.py` (request-local absolute total deadline, partial evidence/report preservation, cancellation propagation, deadline metrics wiring); `research.py` (`deadline_at` propagation, remaining-budget checks/timeout capping, partial evidence); `metrics.py` (bounded deadline allowlist/bool support); docs; tests. `app.py` and `agents.py` required no runtime change.
- The original Tiffin engine files (`ask.py`, `extract.py`, `fetch.py`, `find.py`, `server.py`, `sources.py`) were never modified; SHA-256 hashes remain unchanged against the baseline.

Planned future phases (not implemented): transient-provider retry, model-level aggregation, adaptive budgeting, routing policy.

---

## 8. Test and verification results

Current results (after Phase 2B):

- Complete suite: **795 passed** — 287 Tiffin engine, 75 evidence-retrieval, 227 OpenRouter-agent, 155 pipeline, 30 FastAPI integration, 7 metrics, 14 dashboard.
- `pip check`: clean.
- `git diff --check`: exit 0.
- Six original Tiffin engine SHA-256 hashes: unchanged against baseline.
- No live OpenRouter requests during Phase 2/2A/2B; no Git operations; no dependency changes.

Test strategy (offline, no live API), including implemented coverage:

- Different routed models via `httpx.MockTransport` (vary `model` and `finish_reason`; observability fields covered; aggregation planned).
- Model-level latency measurement via fake stage durations.
- Repeated truncation: empty content + `length`, invalid JSON + `length`, second truncation → terminal `failed` (implemented).
- Invalid JSON + `stop`/`unknown` → full revision budget (no length retry) (implemented).
- Provider errors: HTTP 429/502/503/504 behaviour (safe classified errors implemented; bounded retry planned).
- Timeout interactions: timeout retry independent of length retry; second timeout → terminal `failed` (implemented).
- Retry budget exhaustion: shared length budget across stages; revision counters accurate (implemented).
- Total job deadline exhaustion: fake slow phases and real timers covering expiry before/during retrieval and model stages, partial evidence, response shape, retry/revision stopping, timeout classification, cancellation/races/cleanup, cancellation-resistant coroutines, concurrent request isolation, same absolute deadline propagation, logical deadline vs sync worker threads, bounded metrics (implemented in Phase 2B).
- Concurrent requests: retry and deadline state local per `run_pipeline()` call (implemented).
- Metrics recording failures: `record()` never raises; unknown fields dropped; deadline field validation (implemented).
- No accidental semantic revision consumption: length/timeout retries leave `revisions` unchanged (implemented).

---

## 9. Risks and remaining limitations

- `openrouter/free` routes to unstable free models; a bounded retry may still land on a truncating model twice, ending the request as `failed`.
- Classification is deliberately narrow: `content_not_object` with `finish_reason=length` and other invalid categories remain ordinary failures.
- Token limits are not increased; repeated truncation still terminates early without approval.
- No per-model aggregation exists yet; reliability statistics require post-processing of `logs/metrics.jsonl`.
- The total pipeline deadline is logical, not a hard wall-clock guarantee: cancellation-resistant async coroutines and synchronous `asyncio.to_thread()` workers may outlive the pipeline await and are never forcibly killed (the 55-second OpenRouter HTTP watchdog still bounds each HTTP call).
- Behaviour has not been validated with a new live OpenRouter request since this audit.
- No SQLite persistence; analytics remain a separate roadmap item.

---

## Related documents

- [`AGENTS.md`](../AGENTS.md) — project contract and retry policy.
- [`docs/architecture.md`](architecture.md) — implemented components and retry loop.
- [`docs/api.md`](api.md) — `/research` contract and retry rules.
- [`docs/development.md`](development.md) — test counts and runtime notes.
- [`docs/security-and-privacy.md`](security-and-privacy.md) — privacy boundaries for metrics and dashboard.
- [`docs/analytics-and-dashboard.md`](analytics-and-dashboard.md) — current observability vs planned SQLite analytics.
- [`ROADMAP.md`](../ROADMAP.md) — ten-phase plan; Phase 2 Persistent Analytics is the SQLite item.
