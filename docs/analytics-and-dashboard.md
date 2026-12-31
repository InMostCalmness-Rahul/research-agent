# Analytics and Dashboard

This document separates what `research-agent` **does today** from what is **planned**. Nothing in the "Planned" sections is implemented: there is no database, no persistence layer, no analytics API, and no historical query storage in the current application.

---

# Current implementation

## Metrics collection

`metrics.py` records one structured JSON line per measured stage on the `research_agent.metrics` logger. `app.main()` installs the handlers; without that call nothing is written (tests capture records with `caplog` and never create files).

Every record contains only whitelisted, bounded fields. The complete allowlist is:

| Field | Type | Meaning |
| --- | --- | --- |
| `stage` | text | Which stage produced the record (see below). |
| `ts` | text | UTC timestamp, added by `metrics.record()` (`YYYY-MM-DDTHH:MM:SSZ`). |
| `status` | text | Outcome label for the stage (for example `ok`, `timeout`, an agent error code, or the terminal `/research` status). |
| `action` | text | Which model action was attempted (`summarize` or `evaluate`) on the `openrouter` record. |
| `reason` | text | On `openrouter`/`summarize`/`evaluate`: the response-diagnostic category of a failed parse. On `revision`: what triggered the revision. |
| `model` | text | Sanitized serving model id reported for an HTTP 200 response. |
| `finish_reason` | text | Normalised `finish_reason` of an HTTP 200 response. |
| `request_id` | text | Sanitized provider request id (`x-request-id` or `cf-ray`). |
| `duration_ms` | integer | Stage duration in milliseconds (bounded to one day). |
| `attempt` | integer | Summarizer/evaluator attempt index (0-based). |
| `revision` | integer | Revision index on `revision` records. |
| `revisions` | integer | Revisions actually performed, on the whole-`pipeline` record. |
| `http_status` | integer | HTTP status of the OpenRouter request. |
| `count` | integer | Evidence item count, on the `research` record. |
| `deadline_exhausted` | boolean | Whether the total pipeline deadline ended the request, on the `pipeline` record. |
| `deadline_exhaustion_stage` | string | Bounded stage name (`find`, `inspect`, `open`, `research`, `summarize`, `evaluate`) when the deadline was exhausted. |
| `deadline_budget_ms` | integer | Configured total pipeline deadline in milliseconds (bounded to one day). |
| `remaining_budget_ms` | integer | Remaining total-deadline budget in milliseconds at exhaustion (clamped to zero; bounded). |

Anything else a caller passes is silently dropped. Text values are bounded (80 characters) and stripped of control characters; integers must be finite and in range. `metrics.record()` never raises, so instrumentation cannot interrupt the request it measures.

## Pipeline and stage metrics

| Stage | Recorded by | Fields (beyond `ts`) |
| --- | --- | --- |
| `find`, `inspect`, `open` | `research.py` | `duration_ms`, `status` (`ok`, `timeout`, `blocked`, `error`, `provider_error`, `empty`, or `deadline_exhausted`) |
| `research` | `research.py` | `duration_ms`, `status` (`ok`, `no_evidence`, or `deadline_exhausted`), `count` (evidence items) |
| `openrouter` | `agents.py` | `duration_ms`, `action`, `status` (outcome/error code), `http_status`, `request_id`, `model`, `finish_reason`, `correlation_id`, and `reason` when parsing failed |
| `summarize` | `pipeline.py` | `duration_ms`, `attempt`, `status` (`ok`, an agent error code, `timeout`, `error`, or `deadline_exhausted`), `reason` (diagnostic category, when the failure had one), `correlation_id`, and `technical_retries` |
| `evaluate` | `pipeline.py` | same shape as `summarize` |
| `revision` | `pipeline.py` | `revision`, `duration_ms`, `reason` (trigger: `summarizer_validation`, `summarizer_timeout`, `summarizer_error`, `evaluator_timeout`, `evaluator_error`, `evaluator_malformed`, `evaluator_needs_revision`, `evaluator_failed`) |
| `pipeline` | `pipeline.py` | `duration_ms`, `status` (terminal `/research` status: `approved`, `failed`, or `no_evidence`), `revisions`, `correlation_id`, `deadline_exhausted`, `deadline_budget_ms`, and on deadline exhaustion `deadline_exhaustion_stage` and `remaining_budget_ms` |

The `openrouter` record and the `summarize`/`evaluate` record of the same attempt share the request-scoped `correlation_id`, so they can be joined reliably without recording request content. `technical_retries` counts the bounded token-limit/timeout technical retries consumed for that stage so far; it is never a semantic revision. `deadline_exhausted` is `false` on normal pipeline records that have a configured deadline, and `true` once on the single `pipeline` record when the total deadline ends the request (with `deadline_exhaustion_stage` and `remaining_budget_ms`); external cancellation records no pipeline record. These fields never contain topic, prompt, evidence, report, or key content and are never exposed through the API or dashboard.

## Model metadata

For every HTTP 200 OpenRouter response, the `openrouter` record carries:

- **`model`** — the serving model id reported in the response body, sanitized by `agents.py`: at most 80 ASCII identifier characters (letters, digits, `-_.:/`), and omitted entirely when absent, non-string, empty after cleaning, or if it echoes/contains the configured API key. It is provider-reported, not verified against OpenRouter's model list.
- **`finish_reason`** — normalised to exactly one of `stop`, `length`, `content_filter`, `tool_calls`, `unknown`. Missing, non-string, or provider-specific values become `unknown`. A record for a 200 response always has a `finish_reason`.

These fields are observability data; `finish_reason` is also used internally as the retry signal for token-limit truncation. They are never used for model selection or fallback today.

## Structured response diagnostic categories

When an HTTP 200 payload cannot be used, `agents.py` raises `AgentResponseError` with the unchanged public code `invalid_response` and attaches an internal `category`:

| Category | Meaning |
| --- | --- |
| `body_not_json` | The response body is not valid JSON. |
| `not_object` | The parsed body (or the message content) is not a JSON object. |
| `no_choices` | The body has no `choices` entries. |
| `empty_or_non_string_content` | `choices[0].message.content` is missing, empty, or not a string. |
| `content_not_json` | The content string is not valid JSON (the common truncation signal, typically alongside `finish_reason=length`; eligible for the bounded length retry only when `finish_reason=length`). |
| `content_not_object` | The content parsed to a non-object (for example a JSON array). |

The category is recorded as `reason` on the `openrouter` record and on the corresponding `summarize`/`evaluate` stage record. It says *where* parsing stopped, never what the model wrote: model output, refusal text, prompts, and evidence never enter a record. Categories are internal diagnostics — they never appear in API responses or the dashboard.

## Operational JSONL logging

Two separate local log files exist, both under the gitignored `logs/` directory:

| File | Written by | Contents |
| --- | --- | --- |
| `logs/metrics.jsonl` | `metrics.py` handlers installed by `app.main()` | One JSON object per line: the sanitized stage records above, plus a stderr mirror on the console. |
| `logs/requests.jsonl` | `server.py` request logging | Engine request log (with `account` redacted), predating the research-agent work. |

Both are plain local files with no encryption or retention controls; treat them as sensitive. They are append-only operational logs, not a queryable history: nothing reads them back, aggregates them, or serves them over HTTP.

## Existing dashboard functionality

The dashboard (`web/index.html`, served at `GET /`) is a **single-request view**. It:

- submits one trimmed topic to `POST /research` and shows a loading state (duplicate submissions blocked);
- renders exactly one of `approved`, `failed`, or `no_evidence`, with the report, key points and evidence citations, evidence metadata/text/warnings, limitations, evaluation status, feedback, and revision count;
- labels failed results as unapproved and hides the report panel when `report` is `null`;
- renders all dynamic content with `textContent`/DOM nodes, links only validated HTTP(S) URLs, uses no browser storage, and has no framework, CDN, or build step.

**It does not persist anything.** Reloading or navigating away discards the result. There is no query history, no trend chart, no aggregate statistics, and no metrics/analytics view in the dashboard today. Metrics are visible only in `logs/metrics.jsonl` and on stderr.

---

# Planned: SQLite persistence

*Status: Planned (Phase 2 in [ROADMAP.md](../ROADMAP.md)). Not implemented.*

The intended design, for later implementation:

- **Database:** a single SQLite file at `data/research_agent.db`, created with Python's built-in `sqlite3` — no new third-party dependency.
- **Job identity:** every research run gets a unique `job_id` used to join all of its records.
- **Run outcomes:** successful, failed, and incomplete runs are recorded distinctly (an interrupted process must be detectable as incomplete, not silent).
- **Stage durations:** the same per-stage durations already measured by `metrics.py`, persisted per `job_id`.
- **Provider and model metadata:** provider, serving model id, finish reason, and outcome categories as already captured in Phase 1.
- **Token usage:** actual usage numbers when the provider reports them; never inferred silently.
- **Cost:** actual or estimated cost, with the two clearly distinguished in the schema and in every display. Unavailable cost is recorded as unavailable, never as a fabricated figure.
- **Revision history:** attempts, revision triggers, and evaluation outcomes per run.
- **Evaluation results:** status, revision count, and bounded feedback-channel metadata.
- **Evidence and citation quality metrics:** measurable values such as citation-validity rate (share of key points whose cited IDs exist and validate) and evidence coverage (share of evidence items cited by at least one key point) — computed from validated structures, not from model claims.
- **Schema versioning and migrations:** a versioned schema with an explicit migration path; no silent table rewrites.

**Privacy boundary:** persist safe operational metadata only. Never persist prompts, evidence content, reports, raw model responses, feedback text, API keys, or environment values. This mirrors the `metrics.py` allowlist discipline and must be enforced by tests.

**Separation:** JSONL operational logging and SQLite analytics stay separate. `logs/metrics.jsonl` is an append-only diagnostic stream for troubleshooting; `data/research_agent.db` is a queryable analytics store. Neither is derived from the other at read time, and neither is exposed through the current API.

---

# Planned: dashboard analytics

*Status: Planned (Phases 2, 6, 8, and 9 in [ROADMAP.md](../ROADMAP.md)). Not implemented.*

Once persistent analytics exist, the dashboard is intended to gain history and trend views:

| Planned view | Source |
| --- | --- |
| Total research queries | run records grouped by `job_id` |
| Approval rate | share of runs ending `approved` |
| Average latency | pipeline and stage durations |
| Latency trends | duration percentiles over time |
| Token consumption | provider usage fields when reported |
| Cost tracking | measured vs. estimated cost, clearly distinguished |
| Model usage and reliability | `model`/`finish_reason`/outcome grouped per model |
| Query history | past topics and their outcomes (metadata, not report content) |
| Per-run detailed metrics | one `job_id`: stage durations, attempts, revisions, outcomes |
| Evaluation quality | approval/needs-revision/failure distributions and feedback-channel patterns |
| Revision frequency | revisions per run, grouped by trigger reason |
| Evidence coverage | evidence items cited vs. retrieved |
| Citation validity | key points with valid citations vs. rejected |
| Benchmark comparisons | fixed-question benchmark scores over time |
| Baseline-versus-current quality tracking | `((current_score - baseline_score) / baseline_score) * 100` under consistent conditions |

**Measurement honesty rules** (they apply to every future view):

- Never fabricate a measurement. A value is either **measured** (from stored records), **estimated** (derived with a stated method), or **unavailable** (shown as unavailable).
- Every comparison states its conditions (same questions, same rubric, same evaluation rules); otherwise the comparison is not shown.
- Sample size accompanies every rate or average.
- Nothing in these views may leak prompts, evidence text, reports, feedback text, API keys, or environment values.

---

## Related documents

- [README.md](../README.md)
- [architecture.md](architecture.md) — how metrics are produced in the request flow
- [security-and-privacy.md](security-and-privacy.md) — what may and may not be recorded
- [api.md](api.md) — no analytics endpoints exist today
- [../ROADMAP.md](../ROADMAP.md) — phase status and acceptance criteria
