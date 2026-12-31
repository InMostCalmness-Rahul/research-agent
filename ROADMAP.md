# Roadmap

This document describes the planned development direction of `research-agent` in ten phases. Each phase lists its objective, planned work, dependencies, acceptance criteria, and the expected metrics/dashboard improvements.

**Status labels are based on actual implementation only:**

- **Completed** — the described work exists in this repository and is covered by the automated test suite.
- **In Progress** — work has started but is not complete.
- **Planned** — no implementation work has started.

No completion dates are asserted for any phase. Nothing in this document is implemented unless its status says **Completed**. Planned phases describe intent, not current behaviour; in particular, there is **no database, no persistence layer, no analytics API, and no model selection** in the application today (see [docs/analytics-and-dashboard.md](docs/analytics-and-dashboard.md) for what exists versus what is planned).

---

## Phase 1: Observability and Diagnostics

**Status: Completed for the initial implementation.**

### Objective

Make every research request diagnosable from safe, structured operational records without exposing request content or secrets.

### Completed work

- Structured response diagnostics: HTTP 200 payloads that cannot be used are classified into six internal categories (`body_not_json`, `not_object`, `no_choices`, `empty_or_non_string_content`, `content_not_json`, `content_not_object`) while the public `invalid_response` error contract stays unchanged.
- Model metadata: the sanitized serving model id (at most 80 safe identifier characters, dropped if it echoes the API key) is recorded for HTTP 200 responses.
- Finish-reason normalisation: `finish_reason` is normalised to `stop`, `length`, `content_filter`, `tool_calls`, or `unknown`.
- Pipeline and stage metrics: one JSON line per stage (`find`, `inspect`, `open`, `research`, `openrouter`, `summarize`, `evaluate`, `revision`, `pipeline`) with durations, outcomes, attempts, and revisions.
- Safe operational logging: `metrics.py` allowlists and bounds every field; API keys, environment values, topics, prompts, feedback, URLs, titles, evidence text, report content, and model responses can never be recorded. `app.main()` writes to stderr and the gitignored `logs/metrics.jsonl`.
- Request-scoped correlation IDs: a bounded per-request correlation id (random UUID hex, independent of user content and API keys) is generated once per `run_pipeline()` call and recorded on every stage record via the metrics field allowlist. The `openrouter` request record and the `summarize`/`evaluate` stage record of the same attempt are joined by this correlation id. Bounded `technical_retries` counters are recorded on `summarize` and `evaluate` stage records, incremented only for token-limit/timeout technical retries (never semantic revisions). Both fields are log-only and never appear in API responses or the dashboard.

### Remaining improvements

- **Better refusal diagnostics.** A provider refusal currently surfaces only as `empty_or_non_string_content` plus `finish_reason`; refusal *text* is deliberately never read or recorded. A safe, structured refusal signal (a flag, not content) could distinguish refusals from other empty replies.
- **Metrics failure isolation.** `metrics.record()` already swallows its own errors, but `metrics.install()` (directory creation and file-handler setup) is not yet guarded: an unwritable log path would raise out of `app.main()` instead of degrading to stderr-only metrics.

### Dependencies

None. Builds only on the existing `metrics.py`, `agents.py`, `pipeline.py`, and `research.py` instrumentation.

### Acceptance criteria (for the remaining improvements)

- Refusal, truncation (`finish_reason=length`), and empty-content outcomes are distinguishable in metrics while refusal text stays unrecorded.
- A failing metrics sink can never prevent the application from starting or serving requests.

### Expected metrics and dashboard improvements

- Reliable per-request diagnostics in `logs/metrics.jsonl`.
- Foundation data (model id, outcome, failure category, finish reason, duration) that later phases can aggregate.

---

## Phase 2: Persistent Analytics

**Status: Planned.**

### Objective

Persist safe operational metadata about research runs so quality, latency, and reliability can be tracked over time.

### Planned work

- SQLite database at `data/research_agent.db` using Python's built-in `sqlite3` (no new dependency).
- A unique `job_id` for each research run.
- Persistent records for successful, failed, and incomplete runs.
- Stage-level durations and outcomes.
- Provider and model metadata.
- Actual token usage when the provider reports it; actual or estimated cost, clearly distinguished as measured versus estimated.
- Revision history and evaluation results.
- Measurable evidence and citation quality metrics (for example citation validity rate and evidence coverage).
- Database schema versioning and migrations.
- Analytics APIs serving aggregated history to the dashboard.

**Privacy boundary:** persist safe operational metadata only — never prompts, evidence content, reports, feedback, API keys, or raw model responses. JSONL operational logging (`logs/metrics.jsonl`) stays separate from SQLite analytics; the two serve different purposes and must not be merged.

### Dependencies

- Phase 1 (structured, privacy-safe records) as the data source.
- A schema/migration convention agreed before the first table is created.

### Acceptance criteria

- Each run has a unique `job_id` and a terminal state (successful, failed, or incomplete).
- The database stores no sensitive request content; a test asserts this.
- Schema changes are versioned and migratable without data loss.
- No new third-party dependency is introduced.

### Expected metrics and dashboard improvements

- Historical query counts, approval rate, average latency, latency trends, token consumption, cost tracking, model usage and reliability, query history, per-run detail, evaluation quality, revision frequency, evidence coverage, citation validity, and benchmark comparisons (see [docs/analytics-and-dashboard.md](docs/analytics-and-dashboard.md)).

---

## Phase 3: Provider Abstraction

**Status: Planned.**

### Objective

Isolate provider-specific behaviour behind a provider-neutral interface so the model backend can be exchanged without touching the pipeline.

### Planned work

- A provider-neutral interface for chat-completions-style requests.
- An OpenRouter adapter (the current behaviour, moved behind the interface).
- Standardised response metadata (model id, finish reason, usage, request id) across providers.
- Normalised provider errors mapped onto the existing stable error codes.

### Dependencies

- Phase 1 metadata capture (the fields to standardise already exist for OpenRouter).

### Acceptance criteria

- `pipeline.py` and the prompts do not import provider-specific clients directly.
- The existing public error codes and `/research` response contract are unchanged.
- Adding a second adapter requires no change to validation, evaluation, or revision logic.

### Expected metrics and dashboard improvements

- A `provider` field joinable with the existing `model` field in metrics records, enabling per-provider reliability comparisons later.

---

## Phase 4: Model Capability Registry

**Status: Planned.**

### Objective

Record what each model can actually do so later phases can choose models on evidence rather than assumptions.

### Planned work

- Context limits and output-token limits per model.
- Structured-output capability (`response_format` support) per model.
- Provider availability information.
- Capability verification (checked against provider metadata or observed behaviour, not assumed).
- Reliability information (observed success/failure rates from Phase 1/2 data).

### Dependencies

- Phase 2 (persistent reliability history) for observed numbers.
- Phase 3 (standardised metadata) for consistent capability fields.

### Acceptance criteria

- Every capability entry records its source (provider-declared versus observed).
- No capability is claimed without verification; unverified entries are marked as such.
- The registry is data, not hardcoded branching in the pipeline.

### Expected metrics and dashboard improvements

- Model capability and reliability columns in analytics views, with verified/unverified provenance visible.

---

## Phase 5: Dynamic Token Management

**Status: Planned.**

### Objective

Set task-aware token budgets that fit the actual evidence volume and model limits, reducing truncation without weakening validation.

### Planned work

- Task-aware token budgets.
- Evidence-volume awareness (budgets that respond to how much evidence was retrieved).
- Model context constraints from the Phase 4 registry.
- Output requirements per task.
- Truncation-aware adjustments (react to observed `finish_reason=length`).
- Job-level resource budgets.

### Important principles

- `max_tokens` is an upper bound, not a target. Do not shrink output capacity just to make a slow model finish sooner.
- Never weaken report, evidence, citation, or evaluation validation to accommodate a budget.

### Dependencies

- Phase 1 (`finish_reason` and failure categories detect truncation today).
- Phase 4 (real context/output limits per model).

### Acceptance criteria

- Truncation rate (`content_not_json` with `finish_reason=length`) does not increase after the change.
- Validation rules and the `/research` contract remain byte-for-byte unchanged.
- Budget changes are covered by tests that assert bounds, not exact token counts.

### Expected metrics and dashboard improvements

- Truncation-rate and token-consumption trends per model in analytics views.

---

## Phase 6: Performance-Aware Model Selection

**Status: Planned.**

### Objective

Select a model per request from measured capability, latency, and reliability rather than a single fixed setting.

### Planned work

- Capability-aware selection using the Phase 4 registry.
- Latency history and reliability history per model (Phase 2 data).
- Task compatibility scoring.
- Context and output capacity checks before selection.
- Quality-aware comparisons (approval rate and evaluation outcomes per model).

### Dependencies

- Phases 2, 3, and 4 (history, interface, and capability data).
- Phase 1 diagnostics as the per-request signal source.

### Acceptance criteria

- Selection uses only measured/verified data with stated provenance.
- The public `/research` contract, validation, and evaluation rules are unchanged.
- Selection remains local, deterministic given its inputs, and testable without network access.

### Expected metrics and dashboard improvements

- Per-model latency, reliability, and approval-rate comparisons; model usage breakdowns in analytics views.

---

## Phase 7: Intelligent Failure Recovery

**Status: Planned.**

### Objective

Recover from failures deliberately instead of consuming the revision budget uniformly.

### Planned work

- Structured failure classification (extending the Phase 1 categories).
- Controlled retries with explicit policies per failure class.
- Timeout recovery.
- Rate-limit handling (respecting provider headers where available).
- Invalid-response handling.
- Circuit-breaker considerations for a persistently failing endpoint.
- Explicitly configured fallback models.

**Constraint:** never introduce automatic paid-model fallback without explicit configuration and approval. Any fallback must be opt-in and visible in configuration.

### Dependencies

- Phase 1 categories and metadata.
- Phase 3 normalised provider errors.

### Acceptance criteria

- Every retry/fallback decision is bounded, logged as a metrics record, and covered by tests.
- The existing timeout policy (`MAX_TIMEOUT_RETRIES = 1`) and revision budget semantics remain the default until a reviewed policy replaces them.
- No approval is ever produced by a retry path that bypasses validation or evaluation.

### Expected metrics and dashboard improvements

- Failure-class breakdowns, retry/fallback counts, and recovery-success rates per run in analytics views.

---

## Phase 8: Resource and Cost Management

**Status: Planned.**

### Objective

Understand and bound what each run consumes in tokens, time, and money.

### Planned work

- Token accounting (from provider usage fields when actually reported).
- Request limits per run and per time window.
- Time budgets per run.
- Cost tracking with measured versus estimated values clearly distinguished.
- Per-job resource accounting keyed by `job_id`.
- Resource-consumption analytics.

### Dependencies

- Phase 2 (persistent per-job records).
- Phase 4 (pricing/limit metadata, if available and verified).

### Acceptance criteria

- Measured values are never presented as estimates or vice versa; unavailable values are shown as unavailable, never fabricated.
- Budgets are enforced in code with tests, and enforcement never bypasses validation.

### Expected metrics and dashboard improvements

- Token and cost dashboards with per-model and per-run breakdowns.

---

## Phase 9: Adaptive Optimisation and Benchmarking

**Status: Planned.**

### Objective

Measure quality over time against a fixed benchmark so changes can be shown to help or hurt.

### Planned work

- A fixed set of benchmark questions.
- A consistent evaluation rubric.
- Baseline quality measurement.
- Model comparisons under identical conditions.
- Regression detection.
- Quality trends over time.
- Latency and reliability comparisons.

Use the following formula where meaningful:

```text
((current_score - baseline_score) / baseline_score) * 100
```

Compare equivalent tasks under consistent evaluation conditions only; a score change is meaningless if the questions, rubric, or evidence conditions differ.

### Dependencies

- Phases 2, 4, and 6 (history, capabilities, selection).

### Acceptance criteria

- Benchmarks are reproducible: fixed questions, fixed rubric, recorded configuration per run.
- Baseline versus current comparisons state their conditions.
- No benchmark result is reported without its sample size and conditions.

### Expected metrics and dashboard improvements

- Baseline-versus-current quality tracking, regression alerts, and quality/latency trend charts in analytics views.

---

## Phase 10: Production Readiness

**Status: Planned.**

### Objective

Prepare the application for concurrent, monitored, authenticated operation beyond local single-user use.

### Planned work

- Concurrency testing.
- Load testing.
- Monitoring (alerting on the metrics already being recorded).
- Authentication.
- Security hardening.
- AWS deployment preparation.
- Database migration strategy (building on Phase 2 migrations).
- Backup and recovery.
- Operational reliability (runbooks, failure drills, retention policies).

### Dependencies

- Phase 2 (persistence) for migration, backup, and recovery work.
- All prior phases for the behaviours that must be monitored.

### Acceptance criteria

- No secret, prompt, evidence, or report content is exposed by any new endpoint or log under load.
- Authentication is required before any non-loopback exposure; the default local binding remains `127.0.0.1` until authentication exists.
- Load/concurrency tests are repeatable and record their conditions.
- Backup/restore is tested, not assumed.

### Expected metrics and dashboard improvements

- Operational dashboards (error rates, latency percentiles, saturation) alongside the analytics views from earlier phases.

---

## Related documents

- [README.md](README.md) — project overview and current functionality
- [docs/analytics-and-dashboard.md](docs/analytics-and-dashboard.md) — current observability versus planned persistence and analytics
- [docs/architecture.md](docs/architecture.md) — how the implemented system works today
- [CHANGELOG.md](CHANGELOG.md) — completed work, in order
- [AGENTS.md](AGENTS.md) — development rules and constraints
