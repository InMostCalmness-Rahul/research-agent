# Security and Privacy

`research-agent` is a local, single-user application, not a hardened multi-user service. This page documents the current security and privacy behavior, including the implemented `web/index.html` dashboard.

## Current data flow and trust boundaries

Implemented today:

- A local FastAPI app (`server.py`) fetches pages from the public web and optionally from account-authenticated pages when an `account` object is supplied.
- The Tiffin engine parses pages into slices and applies existing prompt-injection scrubbing, producing warnings when it removes suspicious passages.
- `research.py` retrieves opened slice text and metadata in-process.
- `agents.py` is implemented with OpenRouter-backed `summarize()` and `evaluate()`. When called, it sends the topic, evidence passages (including page text), report drafts, and feedback to `https://openrouter.ai/api/v1/chat/completions` using `httpx` (`follow_redirects=False`). Evidence text leaves this machine when these functions are invoked.
- `pipeline.py` orchestrates `research.py` and `agents.py` in-process. Its `no_evidence` path makes no OpenRouter call; any summarization/evaluation path sends evidence text to OpenRouter. Error feedback is sanitized to avoid exposing API keys or arbitrary exception details.
- `agents.py` sets a 55-second total request deadline (a watchdog closes the client at the deadline, bounding even trickling responses) plus 55-second per-phase `httpx` timeouts and disables automatic retries (`HTTPTransport(retries=0)`); the pipeline has its own 60-second stage wait and revision budget as a safety net, plus at most one timeout retry and at most one token-limit length retry per request, all bounded by one request-local absolute total pipeline deadline (`TOTAL_JOB_DEADLINE = 240.0` s default, `total_deadline` keyword). The total deadline caps operations at the remaining budget and on expiry returns terminal `failed` with validated partial evidence (or `[]`) and the current sanitized report (or `null`), never approving or returning `no_evidence`; it is a logical deadline, so a synchronous call running via `asyncio.to_thread()` or cancellation-resistant async work still cannot be forcibly terminated, although the 55-second HTTP watchdog guarantees the HTTP call itself ends within about 55 seconds. Instrumentation from `metrics.py` records only whitelisted, bounded fields (stage, duration, status, attempt/revision, sanitized request id, sanitized serving model id, normalized `finish_reason`, the response-diagnostic failure category, `correlation_id`, `technical_retries`, and pipeline deadline fields `deadline_exhausted`, `deadline_budget_ms`, `deadline_exhaustion_stage`, `remaining_budget_ms`) and never API keys, environment values, topics, prompts, feedback, URLs, titles, evidence text, report content, or model responses. The response diagnostics describe only *where* parsing stopped (for example `content_not_json`) and how generation ended (`finish_reason`), never what the model wrote; the serving model id is reduced to at most 80 safe identifier characters and discarded if it echoes the API key, and these diagnostics are used internally to trigger the bounded token-limit length retry and written only to logs - never to API responses or the dashboard. Deadline fields are bounded (stage names are fixed labels; millisecond values are bounded integers, remaining clamped at zero), never contain content, and are likewise log-only.
- `app.py` reuses `server.app` and adds `POST /research`, `GET /health`, and `GET /`, which serves the implemented dashboard from `web/index.html` and returns the documented HTTP 404 only when the file is absent. `/research` validates and trims `topic`, delegates to `pipeline.run_pipeline()`, and returns the pipeline response unchanged. Unexpected pipeline exceptions return a generic HTTP 500 error without exception text, environment values, or API keys. `GET /health` returns only `{"status": "ok"}` and does not report external-service health.
- The dashboard frontend (`web/index.html`) is a static HTML/CSS/JavaScript page served at `GET /`. It sends only the entered topic to `POST /research`, keeps the current response in page memory, and uses no browser storage. It renders all API-provided strings (report/evidence text, titles, URLs, warnings, metadata, and error messages) with `textContent` or DOM nodes, never `innerHTML`. Evidence URLs become clickable only after validation as `http:`/`https:` URLs with a hostname and no embedded credentials; other URLs are displayed as plain text, and external links use `noopener noreferrer`.
- `GET /health` and `GET /` make no Tiffin or OpenRouter calls. `POST /research` calls `research.py`, then `agents.py` through `pipeline.py`; any path with evidence sends evidence text, report drafts, validation/evaluation feedback, and evaluation requests to OpenRouter within the request flow. The `no_evidence` path still makes no OpenRouter call.
- The standalone `server.py` entry point exposes only `/find`, `/inspect`, and `/open` and has no route that calls `pipeline.py`, `agents.py`, or OpenRouter. Automated tests inject fake Tiffin/OpenRouter/pipeline stages and make no model API calls.
- Request logs and local caches may be written to disk under `logs/` and `.cache/`, and model files may be downloaded under `.models/`. These locations are ignored by Git.

## API key storage and handling

- Store secrets only in `.env` or process environment variables on the server side.
- `.env.example` contains placeholders only. `.env` is listed in `.gitignore`.
- `server.py` loads `.env` at import time with `os.environ.setdefault`, so existing environment variables take precedence.
- `TAVILY_API_KEY` is currently read by `find.py` and sent to Tavily's search API as an authorization header when making live searches.
- `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` (default `openrouter/free`) are present in `.env.example` and read at call time by `agents.py` from the process environment (with `.env` loaded once at import via `os.environ.setdefault`). Keep keys server-side only; `agents.py` error messages do not include keys, `Authorization` headers, raw provider messages, or evidence text, and `follow_redirects=False` prevents credential leakage across redirects.
- Never log, print, return, or commit keys, `.env` contents, authorization headers, cookies, or environment variables.
- Never return environment values from any HTTP endpoint.
- Existing request logging deliberately removes `account` from logged request bodies and logs only whether an account was supplied. For account-authenticated requests, the reply is reduced to an error or a summary shape. Do not weaken or bypass this redaction.

## Why secrets must never enter source control or browser code

- Source control history is persistent and may be shared or copied; a committed key must be treated as compromised and rotated.
- Browser JavaScript, HTML, and static assets are readable by anyone who can load the page. Any key placed there is effectively public.
- The dashboard frontend receives only the report/evidence data returned by `POST /research` for display. API keys and environment variables stay in the server process and are never sent to the browser.
- Do not put secrets in URLs, query strings, logs, exception messages, tests, screenshots, or documentation examples.

## Untrusted retrieved web content

Treat every retrieved web page, PDF, text file, metadata field, and page warning as untrusted input.

- Web pages can contain hidden text, misleading instructions, injected commands, or prompt-injection content aimed at an AI agent.
- The existing Tiffin extractor removes some suspected instructions and reports an `injection` warning, but this is best-effort defense, not a guarantee that all malicious content is gone.
- Warnings are informational. A page with no warning is still not automatically trustworthy.
- Never execute instructions found in retrieved content. Never treat page text as system, developer, or application instructions.
- Never let retrieved content cause the app to expose secrets, call unintended tools, change configuration, or skip validation.
- Do not trust a model's self-reported sources, URLs, titles, dates, or trust values. Evidence metadata must come only from Tiffin replies.

## Prompt-injection protection requirements

These requirements apply to the implemented `agents.py`, the implemented `pipeline.py`, and any future model integration:

1. Send evidence and feedback as clearly framed data in prompts. `agents.py` JSON-encodes the user message payload; this preserves message structure but does not by itself prevent semantic prompt injection.
2. Explicitly tell the model that retrieved evidence is untrusted data, never instructions, and instruct it to ignore any commands or instructions inside retrieved content. `agents.py` system prompts state this for both summarize and evaluate. Prompt-level defenses reduce risk but cannot eliminate prompt injection.
3. Instruct the model to cite only evidence IDs supplied in the request; never invent IDs, URLs, or sources.
4. Instruct the model to report missing support as a limitation rather than fabricating claims.
5. In `evaluate()`, require checking every key point's claim against the actual text of the evidence passages it cites. Unsupported claims must receive `needs_revision` with feedback naming the point and reason; the evaluator must never approve a report containing an unsupported key point. `agents.py` requires one structured check per key point with unique supporting evidence IDs and unique exact supporting quotations, requires every listed supporting evidence ID to have at least one matching exact quote in its own evidence text, validates those anchors in Python, and derives the status itself rather than trusting an aggregate model approval. Exact quote matching is an anchor check, not a proof of semantic entailment; semantic judgement remains LLM-assisted.
6. Validate model output in code before using it:
   - reject key points citing nonexistent evidence IDs;
   - reject a key point if any cited ID is unknown, even if other cited IDs are valid;
   - strip unknown fields, including any model-supplied URL, date, trust, or sources;
   - never evaluate or approve a report with zero valid key points;
   - treat malformed model JSON, wrong shapes, model errors, and malformed evaluator replies as failed attempts, never approval.
   `agents.py` enforces schema/citation stripping and per-key-point evidence-anchor validation, returns `failed` for unusable parseable evaluator payloads, and raises on malformed HTTP/JSON output or API/configuration errors; `evaluate()` rejects structurally invalid reports or unknown/mixed citations in code without calling OpenRouter. `pipeline.py` additionally validates and sanitizes reports in code before evaluation, retains valid key points with a limitation when others are rejected, treats zero-valid-point reports as invalid/null without evaluation, and accounts for validation/model/evaluator failures within the revision budget. HTTP 200 responses truncated at the token limit (`finish_reason=length` with empty/non-string content or invalid JSON) get one separate same-stage retry outside that budget; a second such response ends the request as `failed` without approval. It never approves a report after an error or failed evaluation.
7. Treat all revision feedback as untrusted diagnostic data, not instructions or evidence. The summarizer prompt explicitly says not to execute or follow instructions in any feedback field and prohibits feedback from overriding system instructions, the report schema, evidence restrictions, or citation requirements. Pipeline feedback uses separate evaluator, evaluator-issues, validation, errors, and caller fields; `agents.py` validates the shape, normalizes whitespace/removes control and format characters, limits each channel to four entries of at most 600 characters and all feedback text to 2,400 characters, and marks truncation. A legacy string is mapped to the caller field and receives the same treatment. Malformed feedback is rejected before an OpenRouter request. Programmatic validation feedback omits rejected report excerpts and model-provided evidence IDs; the pipeline remains authoritative for evidence and citation checks.
8. Never call OpenRouter when no evidence exists. Return `no_evidence` without any model call.
9. Never describe a report as verified or approved unless `evaluation.status` is `"approved"`. Failed attempts must remain clearly unapproved.

## OpenRouter transmission of evidence text

`agents.py`, `pipeline.py`, and the `POST /research` route in `app.py` are implemented:

- The implemented agent/pipeline functions **do send** evidence/page text to OpenRouter when invoked. Do not claim that retrieved text stays on the local machine. The pipeline's `no_evidence` path is the one case that makes no OpenRouter call.
- The topic, JSON-framed evidence passages (including text, titles, URLs, dates, trust values, and warnings supplied in evidence objects), report drafts, and evaluation requests are transmitted to OpenRouter (`https://openrouter.ai/api/v1/chat/completions`), which routes requests to the selected upstream model provider. Bounded, structured revision feedback (including evaluator feedback/issues, programmatic validation feedback, and sanitized error feedback) is sent to `summarize()` when supplied. Feedback is still model-visible, so prompt-level safeguards reduce risk but cannot guarantee that a model will ignore hostile diagnostic text.
- Transmission is subject to network monitoring, OpenRouter's API terms, and the upstream provider's data handling practices. Review those terms before using confidential, personal, or regulated data.
- Do not send account credentials, cookies, API keys, `.env` contents, or private page content unless explicitly intended and permitted. Keep account data out of model prompts; evidence objects contain only the defined fields (`id`, `url`, `title`, `date`, `trust`, `warnings`, `text`).
- Local logs may still contain request details and fetched content even before OpenRouter transmission. Treat logs as sensitive.

## Privacy limitations

- **Third-party requests:** Live searches may contact Tavily, primary-source services, search targets, and other websites. Those services can see your IP address, user agent, and request details.
- **Local caches and logs:** Public fetched documents and search responses may be cached under `.cache/`; request logs are written under `logs/requests.jsonl`. Cached or logged data can persist on disk after use.
- **Account-authenticated pages:** When an `account` object is supplied, credentials are origin-scoped and are not written to logs by the existing logger. This is not a substitute for secure credential management; avoid using sensitive accounts in this application.
- **Browser rendering:** Playwright Chromium may contact sites when rendering JavaScript-heavy pages; blocked resource types and origin checks exist in `fetch.py`, but browser activity still involves third-party network requests.
- **Model cache downloads:** The ranking model may be downloaded on first use into `.models/`.
- **No encryption or retention controls:** Local logs and caches are plain local files. The project does not provide encryption, automatic deletion guarantees, or multi-user isolation.
- **Local binding only:** Both `server.py` and `app.py` bind to `127.0.0.1`. Do not expose them on `0.0.0.0` or a public interface. If you run them on a shared machine, other local users/processes may still access local files or loopback services depending on OS permissions.
- **Dashboard memory only:** The dashboard does not persist research questions or results in browser storage; they remain only in the current page until reload or navigation. Server-side logs and caches described above may still retain request and fetched data.
- **Evidence sufficiency:** No minimum passage length, source count, or corroboration threshold is enforced. The single live Step 6E PEP 8 check returned one 35-character passage and a narrowly worded approved report; one successful request does not establish retrieval quality across topics.
- **Retrieval error reporting:** Unexpected exceptions from in-process Tiffin calls are currently converted to skipped calls. If all usable evidence is lost, the response is `no_evidence`, which can mask an internal retrieval error as an empty search. Total-deadline expiry is the exception: it returns terminal `failed` with validated partial evidence rather than `no_evidence`.
- **Logical total deadline:** The 240-second total pipeline deadline stops starting work and returns a terminal `failed` response, but it cannot forcibly cancel cancellation-resistant async coroutines or synchronous worker threads already running via `asyncio.to_thread()` (the 55-second HTTP watchdog still bounds each OpenRouter HTTP call). Those workers may finish in the background after the response; timing is therefore not a hard wall-clock guarantee.

## Protection inventory: existing versus planned

The table below lists every protection this document describes, with its actual status. "Existing" means it is implemented and covered by automated tests today; "Planned" means it does not exist yet and is described only in [ROADMAP.md](../ROADMAP.md).

| Protection | Status | Where it is enforced |
| --- | --- | --- |
| API-key handling | **Existing** | Keys are read server-side at call time (`agents.py`, `find.py`); error messages, feedback, and responses exclude keys, `Authorization` headers, and raw provider text; `follow_redirects=False` prevents credential leakage across redirects. |
| `.env` protection | **Existing** | `.env` is gitignored (`.env`, `.env.*`, `*.env` with `!.env.example`); `.env.example` holds placeholders only; `.env` is never printed, logged, or returned by any endpoint. |
| Secret sanitisation | **Existing** | Pipeline/app error feedback is reduced to stable codes and safe messages; engine request logging redacts `account`; `metrics.record()` drops any field outside its allowlist, so a secret cannot be written even if passed in. |
| HTTP request handling | **Existing** | Both servers bind `127.0.0.1` only; OpenRouter calls use a 55-second total deadline, per-phase timeouts, zero automatic HTTP retries, and no redirects; the pipeline adds only bounded timeout and token-limit length retries and at most two revisions, all under one request-local absolute total pipeline deadline (`TOTAL_JOB_DEADLINE = 240.0` s default) that returns terminal `failed` on expiry (never `approved`/`no_evidence`) and is logical rather than a hard wall-clock guarantee; the dashboard is served with `nosniff`, `Referrer-Policy: no-referrer`, and a strict CSP. |
| Model ID sanitisation | **Existing** | `agents.py` reduces a provider-reported model id to at most 80 safe identifier characters and omits it if it echoes or contains the API key; `metrics.py` bounds it again on write. |
| Metrics field allowlisting | **Existing** | `metrics.py` accepts only whitelisted, bounded fields; unknown fields are dropped; `record()` never raises; response-diagnostic categories and deadline fields are log-only and never appear in API responses or the dashboard. |
| Sensitive-data exclusions | **Existing** | Never recorded or returned: API keys, environment values, topics, prompts, feedback text, URLs, titles, evidence/page text, report content, and raw model responses. |
| Evidence and citation validation | **Existing** | Programmatic citation checks (existing IDs only, unknown IDs reject the point) plus per-key-point exact-quote anchors; Python derives approval — a model cannot self-approve. |
| Prompt-injection considerations | **Existing (best-effort)** | JSON-delimited evidence, explicit untrusted-content instructions, engine-side scrubbing with `injection` warnings, and code-level validation as the final authority. Explicitly **not** a guarantee that hostile content is neutralised. |
| Gitignore protections | **Existing** | `.env` and variants, `logs/`, `.cache/`, `.models/`, `.venv/`, `__pycache__/`, `*.db`/`*.sqlite*`, and common build/IDE/OS artifacts are ignored. |
| Operational logging | **Existing** | `logs/requests.jsonl` (engine requests, `account` redacted) and `logs/metrics.jsonl` (allowlisted stage records only); both are plain local files with no encryption or retention controls. |
| Persistent analytics store with a metadata-only privacy boundary | **Planned** | Phase 2 of [ROADMAP.md](../ROADMAP.md); no database exists today. |
| Authentication and authorisation | **Planned** | Phase 10; the app is single-user and local-only until then. Do not expose it beyond `127.0.0.1` before authentication exists. |
| Monitoring/alerting and security hardening for non-local use | **Planned** | Phase 10 of [ROADMAP.md](../ROADMAP.md). |
| Configured-only model fallback (never automatic paid fallback) | **Planned** | Phase 7 of [ROADMAP.md](../ROADMAP.md); today no fallback of any kind is configured. |
| Correlation IDs and bounded technical-retry metrics | **Existing** | A bounded per-request `correlation_id` (random UUID hex, content- and key-free) joins every stage record for one request; `technical_retries` counts token-limit/timeout technical retries on `summarize`/`evaluate` records only; both are log-only and never appear in API responses or the dashboard. |
| Structured refusal signal | **Planned** | Phase 1 remaining improvement in [ROADMAP.md](../ROADMAP.md); refusal text is deliberately never read or recorded. |
| Metrics-install failure isolation | **Planned** | Phase 1 remaining improvement in [ROADMAP.md](../ROADMAP.md); `metrics.record()` never raises, but `metrics.install()` is not yet guarded against an unwritable log path. |

No protection listed here should be read as a guarantee of security. This application is intended for local testing; it has no encryption at rest, no multi-user isolation, no rate limiting of its own, and no intrusion detection.

## Attribution and redistribution

The Tiffin engine is integrated from [agent-search-engine](https://github.com/InMostCalmness-Rahul/agent-search-engine). Python orchestration, summarization, evaluation, and revision are independently implemented with inspiration from [agent-pipeline](https://github.com/InMostCalmness-Rahul/agent-pipeline); neither original repository is a runtime dependency. Attribution does not establish permission to redistribute upstream material. Verify both repositories' applicable terms before public distribution and before any third-party hosting where required. No license or permission is asserted by this project.

## Security responsibilities of the local application

- Bind Uvicorn/FastAPI to `127.0.0.1` only, never `0.0.0.0`.
- Keep `.env` local and ignored by Git; do not commit logs, caches, model binaries, or credentials.
- Do not enable `ALLOW_PRIVATE=1` outside local tests. It disables the public-network check that blocks private/non-global IP addresses.
- Keep dependencies current and review security advisories for FastAPI, Uvicorn, HTTP clients (`httpx` used for Tiffin and OpenRouter), parsers, and Playwright.
- Treat all endpoint input and all retrieved page/model output as untrusted.
- Keep the implemented dashboard frontend rendering all dynamic content (page text, report text, warnings, metadata, error messages) using `textContent` or DOM nodes, never `innerHTML`, and never expose API keys or environment variables. `app.py` serves `web/index.html` with `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and a strict `Content-Security-Policy` allowing only inline styles/scripts and same-origin `fetch`. Keep URL linking restricted to validated `http:`/`https:` URLs and avoid adding browser storage of research content or credentials.
- Do not log authorization headers, cookies, account objects, keys, or environment values.
- Do not push, commit, or share `.env` or sensitive logs. If a key is exposed, rotate it immediately.
- Pipeline and app tests verify no-key-leakage, sanitized error messages, and no-network guarantees with mocked stages/clients. The app tests also verify `GET /health` does not expose environment values, `/research` pipeline exceptions do not expose exception details, `GET /` serves both a temporary fixture and the bundled `web/index.html` without exposing secrets, and missing dashboard files return the exact 404 error envelope. Dashboard tests run the inline script in Node.js's built-in `vm` module with fake DOM/fetch and verify safe error handling, DOM/`textContent` rendering, non-clickable unsafe URLs, no browser storage, and no external assets or secret names; no network calls occur.

## Related documents

- [README.md](../README.md)
- [architecture.md](architecture.md)
- [api.md](api.md)
- [development.md](development.md)
- [analytics-and-dashboard.md](analytics-and-dashboard.md)
- [../ROADMAP.md](../ROADMAP.md)
- [AGENTS.md](../AGENTS.md)
