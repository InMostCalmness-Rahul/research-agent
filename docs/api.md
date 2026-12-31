# API Reference

## Status summary

| Endpoint | Status | Notes |
| --- | --- | --- |
| `POST /find` | **Implemented** | Search and rank pages; returns metadata only. |
| `POST /inspect` | **Implemented** | Return ranked outline slices and page warnings. |
| `POST /open` | **Implemented** | Return the content of one slice. |
| `POST /research` | **Implemented** | Validates `topic`, calls `pipeline.run_pipeline()`, returns the pipeline response. |
| `GET /health` | **Implemented** | Returns `{"status": "ok"}` to report local process liveness only. |
| `GET /` | **Implemented** | Serves the research dashboard at `web/index.html`; returns HTTP 404 only if the file is missing. |
| `GET /docs`, `GET /redoc`, `GET /openapi.json` | **Framework-provided** | FastAPI's default interactive API documentation and OpenAPI schema; not custom routes. |

The `/find`, `/inspect`, and `/open` endpoints are defined unchanged in `server.py` as part of the Tiffin engine integrated from [agent-search-engine](https://github.com/InMostCalmness-Rahul/agent-search-engine). The integrated application in `app.py` reuses that same FastAPI `app`, adds `/research`, `/health`, and `/`, and defaults to `http://127.0.0.1:8787`, binding only to `127.0.0.1`.

The `/research` endpoint is new `research-agent` work. Its orchestration, validation, evaluation, and feedback-driven revision behavior is implemented in `pipeline.py` (using `research.py` and `agents.py`) based on [agent-pipeline](https://github.com/InMostCalmness-Rahul/agent-pipeline); neither original repository is a runtime dependency.

## Common behavior for implemented endpoints

- Requests are JSON objects sent with `Content-Type: application/json`.
- Required string fields (`query`, `url`, `slice_id` as applicable) must be non-empty after whitespace trimming; otherwise the handler returns the `unsupported` error.
- A non-object JSON body returns `unsupported` (`Expected a JSON object.`).
- Handled endpoint errors return **HTTP 200** with this envelope:
  ```json
  {
    "error": {
      "code": "unsupported",
      "message": "'query' must be a non-empty string."
    }
  }
  ```
- Success responses do not include an `error` field.
- Handler timeout budgets:
  - `/find`: 19 seconds
  - `/inspect`: 58 seconds
  - `/open`: 58 seconds
- All three endpoints route errors through the same handler; `not_found` is raised by `/open` only. Warning objects can include a `not_found` code for a missing page, which is different from an endpoint error.

### Error codes

| Code | Meaning | Typical cause |
| --- | --- | --- |
| `unsupported` | Request or content is not supported. | Missing/blank required field, invalid `freshness`, non-object body, or unreadable content type. |
| `blocked` | Fetching was blocked. | Private/non-global network target when private access is not enabled, or an HTTP 403/429 response. |
| `not_found` | Requested slice does not exist. | `/open` with an unknown `slice_id`; `/open` only. |
| `internal` | Internal failure, including timeouts. | Timed out request or unexpected server error. |

Actual `message` strings vary by failure and should not be treated as a stable machine-readable contract.

### Warning objects

Warnings appear in `/inspect` and `/open` success replies:

```json
{
  "code": "login_required",
  "detail": "This page needs a login. Its content was not returned."
}
```

Warnings are informational and do not by themselves change the success envelope. Implemented warning codes observed in the source include:

| Code | Example meaning |
| --- | --- |
| `not_found` | Site returned 404/410, or page text says content is missing. |
| `login_required` | Page requires a login and content was not returned. |
| `outdated` | Page text contains an outdated/superseded notice. |
| `injection` | Suspected instructions aimed at an agent were removed from page text. |
| `partial` | Only part of a PDF was read. |

`code` and `detail` are strings; do not rely on warning text being identical across pages.

## Implemented endpoint: `POST /find`

Search for pages and return a small ranked result list. It returns metadata only; it does **not** return page text or warnings.

### Request fields

| Field | Required | Type | Description |
| --- | --- | --- | --- |
| `query` | Yes | non-empty string | Search query. Whitespace is trimmed. |
| `freshness` | No | `null` or object | `null` or `{"max_age_days": <positive integer>}`. Invalid values return `unsupported`. |
| `role` | No | string | Optional role hint used by the engine. |
| `source` | No | object | Optional source search configuration, e.g. `{"search_url": "https://example.org/search?q={query}"}`. |
| `account` | No | object | Optional account context for authenticated fetching. The engine scopes credentials to their origin and does not log account contents. |

### Success response

```json
{
  "results": [
    {
      "url": "https://example.org/report",
      "title": "Example research report",
      "date": "2024-05-01",
      "trust": 0.82,
      "why": "Matches the query and cites a primary document."
    }
  ]
}
```

- `results` contains 0 to 3 items.
- `url`: page URL.
- `title`: cleaned page title, at most 90 characters.
- `date`: ISO `YYYY-MM-DD` string or `null`.
- `trust`: numeric trust value.
- `why`: explanatory string; may be `""`.
- The reply contains exactly these fields per result; it does not contain page text or warnings.

### Example request

```json
{
  "query": "example research question"
}
```

### Example error

```json
{
  "error": {
    "code": "unsupported",
    "message": "'freshness' must be null or {max_age_days: positive integer}."
  }
}
```

## Implemented endpoint: `POST /inspect`

Load a page and return an outline of ranked slices plus page warnings. It does **not** return `url`, `title`, `date`, or `trust`.

### Request fields

| Field | Required | Type | Description |
| --- | --- | --- | --- |
| `url` | Yes | non-empty string | URL of the page to inspect. Whitespace is trimmed. |
| `query` | No | string | Query used to rank slices. Defaults to the page title when omitted or empty. |
| `account` | No | object | Optional account context for authenticated fetching. |

### Success response

```json
{
  "outline": [
    {
      "slice_id": "s1",
      "kind": "section",
      "title": "Results",
      "tokens": 412
    },
    {
      "slice_id": "t2~0-3",
      "kind": "table",
      "title": "Quarterly totals",
      "tokens": 88
    }
  ],
  "warnings": []
}
```

- `outline`: ordered list of slice descriptors.
  - `slice_id`: slice identifier. It may be a plain ID such as `s1`, or a focus ID such as `s3~0-4,9`, `t7~2/0,3`, or `t7~2.`.
  - `kind`: `section`, `table`, or `chart`.
  - `title`: slice title.
  - `tokens`: token count.
- `warnings`: list of `{"code", "detail"}` objects; may be empty.
- Does not include URL, title, date, or trust in the reply.

### Example request

```json
{
  "url": "https://example.org/report",
  "query": "example research question"
}
```

### Example error

```json
{
  "error": {
    "code": "blocked",
    "message": "Private network addresses are not allowed."
  }
}
```

## Implemented endpoint: `POST /open`

Open one slice from a page and return its content. It does **not** return `url`, `title`, or `trust`.

### Request fields

| Field | Required | Type | Description |
| --- | --- | --- | --- |
| `url` | Yes | non-empty string | URL of the page containing the slice. Whitespace is trimmed. |
| `slice_id` | Yes | non-empty string | Slice identifier from `/inspect`, including focus IDs. Whitespace is trimmed. |
| `account` | No | object | Optional account context for authenticated fetching. |

### Success response

```json
{
  "slice_id": "s1",
  "kind": "section",
  "content": "The opened text of the selected slice...",
  "date": "2024-05-01",
  "warnings": []
}
```

- `slice_id`: opened slice identifier.
- `kind`: `section`, `table`, or `chart`. (For a focus ID opened as a derived view, the returned kind is `table` when the focused ID starts with `t`, otherwise `section`.)
- `content`: opened slice text.
- `date`: string or `null`.
- `warnings`: list of `{"code", "detail"}` objects; may be empty.
- Does not include URL, title, or trust in the reply.

### Example request

```json
{
  "url": "https://example.org/report",
  "slice_id": "s1"
}
```

### Example error

```json
{
  "error": {
    "code": "not_found",
    "message": "No such slice."
  }
}
```

## Endpoint: `POST /research`

**Status: implemented in `app.py`.**

The route validates and trims `topic`, then calls `pipeline.run_pipeline()` and returns its documented response unchanged. The pipeline contract is specified in `AGENTS.md` and implemented by `pipeline.run_pipeline()` (using `research.py` and `agents.py`). Calling this endpoint with usable evidence sends retrieved evidence text to OpenRouter.

### Request

```json
{
  "topic": "research question"
}
```

- `topic` must be a non-empty string after trimming; missing, non-string, blank, malformed JSON, or non-object JSON bodies are rejected.
- Otherwise the route returns **HTTP 400**:

```json
{
  "error": {
    "code": "invalid_request",
    "message": "'topic' must be a non-empty string."
  }
}
```

### Response shape

Exactly these top-level fields:

```json
{
  "status": "approved | failed | no_evidence",
  "topic": "the trimmed request topic",
  "report": {
    "title": "...",
    "key_points": [
      {
        "text": "...",
        "evidence_ids": ["e1"]
      }
    ],
    "takeaway": "...",
    "limitations": []
  },
  "evidence": [
    {
      "id": "e1",
      "url": "https://example.org/report",
      "title": "Example research report",
      "date": "2024-05-01",
      "trust": 0.82,
      "warnings": [],
      "text": "Opened slice text..."
    }
  ],
  "evaluation": {
    "status": "approved | failed",
    "feedback": "...",
    "revisions": 0
  }
}
```

If an unexpected pipeline exception escapes, the route returns **HTTP 500** with a generic safe error and no exception details, environment values, or API keys:

```json
{
  "error": {
    "code": "internal",
    "message": "Internal server error."
  }
}
```

### Statuses

| Status | Meaning |
| --- | --- |
| `approved` | `report` is non-null and `evaluation.status == "approved"`. Every key point was checked and supported. |
| `failed` | No approved evaluation was obtained within budget. `evaluation.status == "failed"`; `report` is the final sanitized report or `null` if the final attempt produced no valid report. Never label such a report verified or approved. |
| `no_evidence` | No usable evidence was retrieved; no OpenRouter call is permitted. `report` is `null`, `evidence` is `[]`, and `evaluation` is `null`. |

`evaluation.revisions` is the number of revisions actually performed after the initial report, from `0` to `2`.

**Operational caveat:** `research.py` currently converts Tiffin call exceptions into skipped calls. If that leaves no evidence, the response is `no_evidence`; callers cannot distinguish an empty search from an unexpected internal retrieval failure using this response alone.

### No-evidence response

```json
{
  "status": "no_evidence",
  "topic": "example research question",
  "report": null,
  "evidence": [],
  "evaluation": null
}
```

### Approved response example

```json
{
  "status": "approved",
  "topic": "example research question",
  "report": {
    "title": "Example research question",
    "key_points": [
      {
        "text": "The report supports this point.",
        "evidence_ids": ["e1"]
      }
    ],
    "takeaway": "The supported takeaway.",
    "limitations": []
  },
  "evidence": [
    {
      "id": "e1",
      "url": "https://example.org/report",
      "title": "Example research report",
      "date": "2024-05-01",
      "trust": 0.82,
      "warnings": [],
      "text": "Opened slice text supporting the point."
    }
  ],
  "evaluation": {
    "status": "approved",
    "feedback": "All key points are supported by the cited evidence.",
    "revisions": 0
  }
}
```

### Report and evaluation rules

- Report fields: non-empty `title`; non-empty `key_points` list; non-empty `takeaway`; `limitations` list of strings (may be empty).
- Every key point has non-empty `text` and non-empty `evidence_ids`, and every ID must exist in the evidence lookup.
- Unknown model fields (including model-supplied URL, date, trust, or sources) are ignored and never returned.
- Programmatic validation rejects key points citing unknown IDs. If some valid points remain, they are retained and a limitation describes the rejected points. If zero valid key points remain, the sanitized report is `null` for that attempt and is never evaluated or approved.
- At most two revisions after the initial report (three summarization attempts and three evaluation calls maximum). Stage timeouts are budgeted separately: a summarizer or evaluator timeout gets at most one timeout-triggered retry per request (both stages share it), a second timeout ends the request as `failed` with the revisions actually performed, and a timeout never produces approval. Token-limit responses (`finish_reason` `length` with empty/non-string content or non-empty content that fails JSON parsing) are also budgeted separately: at most one length-triggered retry per request (both stages share it) repeats the identical stage call without consuming a revision, and a second such response ends the request immediately as `failed` with the revisions actually performed, the current attempt's sanitized report (or `null` when summarization failed), and explicit error feedback. Other invalid responses (including invalid JSON with a `finish_reason` other than `length`) keep the full two-revision budget.
- One absolute monotonic total deadline (`TOTAL_JOB_DEADLINE = 240.0` seconds by default; overridable via `pipeline.run_pipeline(..., total_deadline=...)`, `None` disables) starts when pipeline execution begins and covers research retrieval, summarization, evaluation, semantic revisions, and technical retries without being reset. Remaining budget is checked before every operation and effective timeouts are capped at it. On expiry, no further operation, retry, or revision starts and the response is terminal `failed` (never `approved` and never `no_evidence`) with explicit sanitized deadline feedback, revisions actually performed, validated partial evidence retrieved so far (or `[]`), and the current attempt's sanitized report (or `null`). Deadline expiry does not consume the timeout or length retry budgets. External cancellation propagates as `asyncio.CancelledError` rather than becoming a response. The deadline is logical, not a hard wall-clock guarantee (cancellation-resistant coroutines and synchronous worker threads are not killed). Deadline fields are internal/operational only and never appear in API responses.
- `evaluation.revisions` is always the number of revisions actually performed after the initial report (`0` to `2`); timeout-triggered retries advance to the next attempt and are counted, while same-attempt token-limit length retries are not revisions.
- Evaluator feedback, programmatic validation feedback, and summarizer/evaluator error feedback must be supplied to every subsequent revision.
- Evaluator status `needs_revision` is intermediate only and is never returned as the final `/research` status.
- If evidence is empty, no OpenRouter call is made and the response is `no_evidence`.
- Response diagnostics - the internal failure category (for example `content_not_json`), the serving model id, and `finish_reason` - are used internally for retry decisions and recorded only in operational logs. They never appear in any API response or dashboard field, and the response schemas above are unchanged. Deadline metrics (`deadline_exhausted`, `deadline_exhaustion_stage`, `deadline_budget_ms`, `remaining_budget_ms`) are likewise log-only and never appear in API responses.

## Endpoint: `GET /health`

**Status: implemented in `app.py`.**

Returns HTTP 200 with:

```json
{
  "status": "ok"
}
```

This reports only that the local application process is running. It does not expose environment variables, API keys, or exception details, and it does not claim that OpenRouter, Tavily, or search targets are healthy.

## Static page: `GET /`

**Status: implemented in `app.py`.**

Returns HTTP 200 with the implemented dashboard from `web/index.html` (`text/html`), resolved relative to `app.py` rather than the process working directory. If the file is missing, the route returns HTTP 404 with:

```json
{
  "error": {
    "code": "not_found",
    "message": "Dashboard not found."
  }
}
```

The dashboard is a plain HTML/CSS/JavaScript page with no build step or external assets. It calls `POST /research` with `{"topic": "..."}` and renders `approved`, `failed`, and `no_evidence` responses. It treats all API content as untrusted text, renders dynamic content using DOM nodes/`textContent`, and links evidence URLs only when they are valid `http:`/`https:` URLs. It does not store results or credentials in browser storage and exposes no API keys or environment values. `GET /` itself makes no OpenRouter or Tiffin call.

## Framework-provided API documentation routes

FastAPI serves its default documentation routes for the shared application (no custom code is involved):

| Route | Returns |
| --- | --- |
| `GET /docs` | Swagger UI (`text/html`). |
| `GET /redoc` | ReDoc reference page (`text/html`). |
| `GET /openapi.json` | The OpenAPI schema as JSON. |

The schema currently lists `POST /find`, `POST /inspect`, `POST /open`, `POST /research`, and `GET /health`. `GET /` is registered with `include_in_schema=False` and therefore does not appear in it. Schema contents describe routes and models only — they never include environment values, API keys, or example credentials.

There are **no analytics, metrics, history, or database endpoints**. Operational metrics are written only to logs (see [analytics-and-dashboard.md](analytics-and-dashboard.md)); nothing in this API reads or serves them.

## Related documents

- [README.md](../README.md)
- [architecture.md](architecture.md)
- [development.md](development.md)
- [security-and-privacy.md](security-and-privacy.md)
- [analytics-and-dashboard.md](analytics-and-dashboard.md)
- [../ROADMAP.md](../ROADMAP.md)
- [AGENTS.md](../AGENTS.md)
