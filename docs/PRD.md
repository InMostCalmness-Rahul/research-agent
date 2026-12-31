# Product Requirements Document — research-agent

**Status:** Implemented (v0 baseline)

**Scope:** One local Python AI research application: question → evidence (Tiffin search engine) → report (OpenRouter) → evaluation → web dashboard.

This document is the authoritative product specification for `research-agent`. It consolidates the detailed behaviour, contracts, and constraints that the implementation must satisfy. Source-of-truth files: `AGENTS.md`, `docs/architecture.md`, `docs/api.md`, `docs/development.md`, `docs/security-and-privacy.md`, `docs/openrouter-runtime-reliability.md`, `ROADMAP.md`, `CHANGELOG.md`.

---

## 1. Product overview

### Intended workflow

```
research question → source discovery → source inspection → evidence extraction
    → AI report generation → evidence and citation validation → report evaluation
    → feedback-driven revision → final report and evidence → web dashboard
```

### What is implemented

| Area | Status | Location |
|------|--------|----------|
| Tiffin search engine (integrated from `agent-search-engine`) | Implemented | `server.py`, `find.py`, `fetch.py`, `extract.py`, `sources.py` |
| Tiffin HTTP API: `POST /find`, `POST /inspect`, `POST /open` | Implemented | `server.py` |
| Manual engine helper | Implemented | `ask.py` |
| In-process evidence retrieval (new in `research-agent`) | Implemented | `research.py` |
| OpenRouter summarization/evaluation module (new) | Implemented | `agents.py` (via `httpx`) |
| Research pipeline with validation and revisions | Implemented | `pipeline.py` |
| Safe stage metrics and response diagnostics | Implemented | `metrics.py` |
| `POST /research`, `GET /health`, dashboard route | Implemented | `app.py` |
| Web dashboard | Implemented | `web/index.html` (plain HTML/CSS/JavaScript; served at `GET /`) |

### What is not implemented (planned only)

| Area | Status | Reference |
|------|--------|-----------|
| SQLite persistence / persistent analytics store | Planned | ROADMAP.md Phase 2 |
| Authentication and authorization | Planned | ROADMAP.md Phase 10 |
| Per-model dashboards / analytics APIs | Planned | docs/analytics-and-dashboard.md |
| Historical query storage / trend graphs | Planned | docs/analytics-and-dashboard.md |
| Automatic model fallback / paid model routing | Planned | ROADMAP.md Phase 7 |
| Per-model aggregation / adaptive budgeting | Planned | docs/openrouter-runtime-reliability.md |

---

## 2. Component architecture

### High-level diagram

```mermaid
flowchart TD
    Browser["Browser dashboard<br/>web/index.html"] -->|"POST /research {topic}"| App["app.py<br/>validates and trims topic"]
    App -->|"invalid topic"| E400["HTTP 400<br/>invalid_request"]
    App -->|"valid topic"| Pipe["pipeline.run_pipeline(topic)<br/>one request-local absolute total deadline"]
    Pipe --> Research["research.py<br/>in-process Tiffin calls<br/>same absolute deadline"]
    Research --> Find["server.do_find<br/>(<= 3 pages)"]
    Find --> Inspect["server.do_inspect<br/>per page"]
    Inspect --> Open["server.do_open<br/>slices within budget"]
    Open -->|"no usable evidence"| NoEv["no_evidence response<br/>(no model call)"]
    Open -->|"evidence items"| Lookup["evidence lookup<br/>{id: item}"]
    Lookup --> Sum["agents.summarize()<br/>httpx -> OpenRouter<br/>max_tokens 2048, 55 s deadline"]
    Sum --> Valid{"programmatic<br/>report validation"}
    Valid -->|"0 valid key points"| FailAttempt["failed attempt<br/>+ validation feedback"]
    Valid -->|"valid report"| Eval["agents.evaluate()<br/>per-key-point checks + quotes<br/>max_tokens 4096"]
    Eval -->|"approved"| OK["status: approved"]
    Eval -->|"needs_revision / failed / error"| Rev{"revisions left?<br/>(max 2, 1 timeout retry,<br/>1 length-truncation retry)"}
    Rev -->|"yes"| Sum
    Rev -->|"no"| Failed["status: failed<br/>final report or null"]
    Pipe -.->|"deadline exhausted"| DeadlineFail["status: failed<br/>partial evidence, current report or null<br/>never approved / never no_evidence"]
    OK --> Resp["JSON response:<br/>status, topic, report, evidence, evaluation"]
    Failed --> Resp
    DeadlineFail --> Resp
    NoEv --> Resp
    Resp -->|"JSONResponse"| Browser
```

### Component responsibilities

| Component | Role |
|-----------|------|
| `server.py` | Integrated Tiffin FastAPI app; lifespan creates `app.state.fetcher`; exposes `/find`, `/inspect`, `/open` |
| `find.py` / `fetch.py` / `extract.py` / `sources.py` | Integrated Tiffin engine: search, fetching, extraction, primary-source connectors |
| `ask.py` | Integrated manual helper for exercising engine endpoints |
| `research.py` | In-process calls to `server.do_find`/`do_inspect`/`do_open`; returns normalized evidence items; total-deadline aware |
| `deadline.py` | Stdlib-only total-pipeline-deadline primitives: `PipelineDeadlineExhausted`, `await_with_limits()` |
| `agents.py` | OpenRouter `summarize()`/`evaluate()` via direct `httpx`; structured JSON, validation, prompt safeguards |
| `pipeline.py` | Orchestrates research → summarize → validation → evaluate → revision loop; builds `/research` response |
| `metrics.py` | Allowlisted, bounded per-stage metrics; never records keys/topics/prompts/evidence/report/model output |
| `app.py` | Reuses `server.app`; adds `/research`, `/health`, `/`; binds `127.0.0.1` only |
| `web/index.html` | Plain HTML/CSS/JavaScript dashboard; `textContent`/DOM rendering; no framework/CDN/storage |

---

## 3. Request lifecycle (POST /research)

1. **Request.** `app.py` rejects malformed/non-object JSON or a blank `topic` with HTTP 400 `invalid_request`; otherwise trims the topic and calls `pipeline.run_pipeline()`.
2. **Deadline creation.** One request-local absolute monotonic total deadline (`TOTAL_JOB_DEADLINE = 240.0` s default, `total_deadline` keyword, `None` disables) is created before retrieval starts.
3. **Evidence retrieval.** `research.py` calls `server.do_find` (at most 3 pages), `do_inspect` per page, and `do_open` on outline slices within the global open budget. Each call has its own timeout capped by the remaining deadline budget. Total-deadline expiry raises an internal deadline signal carrying validated partial evidence instead of returning `[]`.
4. **Evidence preparation.** Pipeline builds an explicit `{id: item}` lookup. Prompt passages are bounded at `EVIDENCE_TEXT_LIMIT = 4000` chars for the model payload; full text is kept for validation.
5. **Report generation.** `agents.summarize(topic, evidence, feedback=None)` sends a structured-JSON request to `https://openrouter.ai/api/v1/chat/completions` with `response_format={"type": "json_object"}`, `max_tokens = 2048`, and a 55-second hard total deadline.
6. **Report validation.** Every report is validated in code before use: required fields, non-empty strings, every cited evidence ID must exist. Unknown IDs reject that key point; surviving points retained with a limitation; zero valid key points fails the attempt without evaluation.
7. **Evaluation.** `agents.evaluate()` requests one structured check per key point with exact supporting quotations. Python validates every anchor and derives `approved`, `needs_revision`, or `failed`. A model-supplied aggregate status is ignored.
8. **Revision handling.** Anything short of approval becomes bounded structured feedback for the next attempt. At most two revisions after the initial report.
9. **Final approval or failure.** `approved` requires a Python-derived approved evaluation and an unexpired deadline. Otherwise `failed` with the final attempt's sanitized report (or `null`) and last explicit feedback.
10. **API response.** `app.py` returns the pipeline object unchanged with exactly `status`, `topic`, `report`, `evidence`, `evaluation`.

---

## 4. Response contract (POST /research)

### Request

```json
{ "topic": "research question" }
```

- `topic` must be non-empty after trimming; otherwise HTTP 400:
  ```json
  { "error": { "code": "invalid_request", "message": "'topic' must be a non-empty string." } }
  ```

### Response shape

Exactly these top-level fields:

```json
{
  "status": "approved | failed | no_evidence",
  "topic": "...",
  "report": {
    "title": "...",
    "key_points": [ { "text": "...", "evidence_ids": ["e1"] } ],
    "takeaway": "...",
    "limitations": []
  },
  "evidence": [ { "id", "url", "title", "date", "trust", "warnings", "text" } ],
  "evaluation": { "status": "approved | failed", "feedback": "...", "revisions": 0 }
}
```

### Statuses

| Status | Meaning |
|--------|---------|
| `approved` | `report` non-null and `evaluation.status == "approved"` |
| `failed` | No approved evaluation obtained within budget; `evaluation.status == "failed"`; never label as verified/approved |
| `no_evidence` | No usable evidence retrieved; no OpenRouter call; `report: null`, `evidence: []`, `evaluation: null` |

`evaluation.revisions` is the number of revisions actually performed (0–2).

---

## 5. Key behavioural constraints

### Retry budgets (independent of each other)

| Budget | Value | Scope |
|--------|-------|-------|
| Semantic revisions | `MAX_REVISIONS = 2` (max 3 summarizer + 3 evaluator attempts) | Per request |
| Timeout-triggered retries | `MAX_TIMEOUT_RETRIES = 1` | Shared across summarize/evaluate stages |
| Token-limit length retries | `MAX_LENGTH_RETRIES = 1` | Shared across stages; independent of timeouts |

- A `finish_reason == "length"` HTTP 200 response whose content is empty/non-string (`empty_or_non_string_content`) or non-empty but not valid JSON (`content_not_json`) is provider token-limit truncation, **not** a content defect: one same-stage retry without consuming a revision; a second such response ends the request as `failed`.
- Ordinary invalid responses (including `content_not_json` with `finish_reason` other than `length`) keep the full 2-revision budget.

### Total pipeline deadline

- `TOTAL_JOB_DEADLINE = 240.0` s default; created once at `run_pipeline()` entry; propagated unchanged through all stages; never reset.
- Remaining budget checked before every operation; effective timeouts capped at remaining budget.
- Expiry returns terminal `failed` (never `approved`, never `no_evidence`) with validated partial evidence, current sanitized report (or `null`), accurate revisions, explicit sanitized deadline feedback; does not consume timeout/length retry budgets.
- Logical deadline: cancellation-resistant coroutines and synchronous `asyncio.to_thread()` workers are not forcibly killed; no hard wall-clock guarantee.

### Evidence and citation rules

- Evidence items `{id, url, title, date, trust, warnings, text}` come exclusively from Tiffin replies, never from the model.
- `id` is deterministic sequential (`e1`, `e2`, …); evidence metadata (`url`, `title`, `date`, `trust`, `warnings`) from `/find`; `text` from opened slice content; `date` from `/open` if present else `/find` else `null`.
- `warnings` is the deduplicated union of `/inspect` and `/open` warnings.
- Programmatic validation rejects key points citing unknown evidence IDs; partial rejection retains valid points plus a limitation; zero valid key points → sanitized report `null` for that attempt, never evaluated or approved.

### OpenRouter integration

- Direct `httpx` client to `https://openrouter.ai/api/v1/chat/completions`; no OpenAI SDK; `HTTPTransport(retries=0)`; `follow_redirects=False`.
- `REQUEST_TIMEOUT = 55.0` s hard total deadline per call (watchdog closes the client).
- `SUMMARIZE_MAX_TOKENS = 2048`; `EVALUATE_MAX_TOKENS = 4096`.
- `OPENROUTER_API_KEY` (required) and `OPENROUTER_MODEL` (default `openrouter/free`) read at call time from environment/.env.
- Evidence text **leaves this machine** when summarize/evaluate are invoked. Do not claim it stays local.
- Response diagnostics (failure category, serving model id, normalized `finish_reason`) are recorded in metrics only; never in API responses or dashboard.

### Dashboard

- Single static file `web/index.html`; no framework, build step, CDN, external asset, or browser storage.
- Renders `approved`, `failed`, `no_evidence` with distinct styling.
- All dynamic content via `textContent`/DOM nodes; links only for validated HTTP(S) URLs; external links use `_blank` with `noopener noreferrer`.
- Duplicate submissions blocked while a request runs.

### Security and privacy

- Binds `127.0.0.1` only; not hardened for public exposure.
- API keys server-side only; never logged, returned, or sent to browser.
- `.env` gitignored; `.env.example` placeholders only.
- All retrieved content treated as untrusted data; prompt-injection best-effort only, not a guarantee.
- No encryption at rest; no multi-user isolation; no retention controls; local logs/caches are plain files.

---

## 6. Test suite

| File | Count | Notes |
|------|-------|-------|
| `tests/test_engine.py` | 287 | Integrated Tiffin engine tests (baseline; must stay unchanged) |
| `tests/test_research.py` | 75 | Evidence-retrieval tests (fake Tiffin stages) |
| `tests/test_agents.py` | 227 | Mocked OpenRouter tests (`httpx.MockTransport`; no network/key) |
| `tests/test_pipeline.py` | 155 | Mocked pipeline tests (no network/key) |
| `tests/test_app.py` | 30 | FastAPI integration tests |
| `tests/test_metrics.py` | 7 | Metrics allowlist/privacy tests |
| `tests/test_dashboard.py` | 14 | Dashboard behaviour/security tests (Node.js `vm`; skips without `node`) |
| **Total** | **795** | Complete suite passes; no external network calls |

---

## 7. Detailed documents cross-reference

| Document | Purpose |
|----------|---------|
| `docs/architecture.md` | Components, request lifecycle, evidence flow, design decisions |
| `docs/api.md` | Full Tiffin + `/research` endpoint contracts with request/response examples |
| `docs/development.md` | Setup, dependency installation, test commands, troubleshooting, contribution workflow |
| `docs/security-and-privacy.md` | Trust boundaries, key handling, OpenRouter transmission, privacy limits, protection inventory |
| `docs/analytics-and-dashboard.md` | Current metrics/observability vs planned SQLite analytics and dashboard views |
| `docs/openrouter-runtime-reliability.md` | OpenRouter retry policies, deadline behaviour, failure classification, root causes, proposed phases |
| `docs/PRD.md` | This document — product requirements and detailed specification |
| `AGENTS.md` | Authoritative implementation specification (coding-agent contract) |
| `ROADMAP.md` | Ten-phase plan with implemented vs planned status |
| `CHANGELOG.md` | Change history |

---

## 8. Known limitations

- Runs locally on `127.0.0.1` only; not production-hardened.
- `openrouter/free` routes to rate-limited free models with intermittent availability; no automatic paid fallback.
- `no_evidence` can mask an internal Tiffin error as an empty search (distinguishable from total-deadline exhaustion, which returns `failed` with partial evidence).
- Cancellation-resistant coroutines and synchronous worker threads may outlive the pipeline await; no hard wall-clock return is guaranteed.
- No SQLite persistence, analytics APIs, historical query storage, or per-model dashboards today (all planned).
- Exact quotation matching validates evidence anchors but does not mathematically prove semantic entailment.
- One live successful `approved` OpenRouter run (2026-12-31) proves the end-to-end path can succeed; it does not establish statistical reliability or production readiness.

---

## 9. Attribution

The Tiffin engine is integrated unchanged from [`agent-search-engine`](https://github.com/InMostCalmness-Rahul/agent-search-engine). Python orchestration, summarization, evaluation, and revision are independently implemented with inspiration from [`agent-pipeline`](https://github.com/InMostCalmness-Rahul/agent-pipeline). Neither original repository is a runtime dependency. Attribution is not a license grant; verify upstream redistribution terms before public distribution.
