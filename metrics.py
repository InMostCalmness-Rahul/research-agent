"""Safe performance instrumentation for research-agent.

Records one structured JSON line per stage through the ``research_agent.metrics``
logger so runs can be diagnosed without exposing request content:

- Tiffin stages in ``research.py``: ``find``, ``inspect``, ``open``, ``research``.
- OpenRouter requests in ``agents.py``: stage ``openrouter`` with duration,
  action, outcome, HTTP status, sanitized provider request id, the sanitized
  serving model id, the normalized ``finish_reason``, and (on a failed
  parse) the response-diagnostic category.
- Model stages in ``pipeline.py``: ``summarize``, ``evaluate``, ``revision``,
  and the whole request as ``pipeline``.  Pipeline records also carry
  ``deadline_exhausted`` and the configured ``deadline_budget_ms``; when the
  total pipeline deadline is exhausted they additionally carry
  ``deadline_exhaustion_stage`` and the bounded ``remaining_budget_ms``
  (clamped at zero).

Safety rules enforced here, not left to callers:

- Only whitelisted field names are ever written; unknown fields are dropped.
- Text fields are bounded and stripped of control characters; numeric fields
  must be finite and within bounds.
- API keys, environment values, authorization headers, topics, prompts,
  revision feedback, URLs, titles, evidence/page text, report content, and
  model responses are never accepted by this module, so they cannot reach a
  record.  ``model`` and ``finish_reason`` are provider metadata sanitized
  by ``agents.py`` before they get here and are bounded again on write.

``record()`` only emits a log record.  Nothing is written anywhere until
``install()`` is called (``app.main()`` does that); without handlers the INFO
records are discarded, so tests and imports never create files.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import time
import uuid
from typing import Any

LOGGER_NAME = "research_agent.metrics"
LOGGER = logging.getLogger(LOGGER_NAME)

MAX_TEXT_CHARS = 80
MAX_DURATION_MS = 24 * 60 * 60 * 1000  # one day
MAX_COUNT = 1_000_000

# The complete set of fields a record may contain (plus the computed "ts").
# Anything a caller passes that is not listed here is silently dropped.
_ALLOWED_FIELDS = (
    "stage",
    "status",
    "action",
    "reason",
    "model",
    "finish_reason",
    "request_id",
    "correlation_id",
    "duration_ms",
    "attempt",
    "revision",
    "revisions",
    "technical_retries",
    "http_status",
    "count",
    "deadline_exhausted",
    "deadline_exhaustion_stage",
    "deadline_budget_ms",
    "remaining_budget_ms",
)

_TEXT_FIELDS = {
    "stage",
    "status",
    "action",
    "reason",
    "model",
    "finish_reason",
    "request_id",
    "correlation_id",
    "deadline_exhaustion_stage",
}
_BOOL_FIELDS = {"deadline_exhausted"}
_INT_FIELDS = {
    "duration_ms": MAX_DURATION_MS,
    "attempt": 10,
    "revision": 10,
    "revisions": 10,
    "technical_retries": 100,
    "http_status": 999,
    "count": MAX_COUNT,
    "deadline_budget_ms": MAX_DURATION_MS,
    "remaining_budget_ms": MAX_DURATION_MS,
}

# Request-scoped correlation id, independent of user content and never derived
# from the topic, API key, evidence, or report.  Set once per pipeline request
# and read by ``record()`` so every stage record for that request shares it.
_CORRELATION_ID: "contextvars.ContextVar[str | None]" = contextvars.ContextVar(
    "research_agent.correlation_id", default=None
)

__all__ = [
    "LOGGER_NAME",
    "record",
    "elapsed_ms",
    "install",
    "uninstall",
    "get_correlation_id",
    "set_correlation_id",
    "reset_correlation_id",
]


def _clean_text(value: Any) -> str | None:
    """Bound a text value and strip control characters."""
    if not isinstance(value, str):
        return None
    cleaned = "".join(
        ch for ch in value.strip() if ch.isprintable()
    )[:MAX_TEXT_CHARS].strip()
    return cleaned or None


def _clean_int(value: Any, maximum: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > maximum:
        return None
    return value


def elapsed_ms(started: float) -> int:
    """Milliseconds elapsed since ``started`` (``time.perf_counter()``)."""
    return max(0, round((time.perf_counter() - started) * 1000))


def record(stage: str, **fields: Any) -> None:
    """Emit one sanitized metrics record at INFO.

    ``stage`` names the measured stage.  Only whitelisted keywords are kept:
    ``status``, ``action``, ``reason``, ``model``, ``finish_reason``,
    ``request_id``, ``deadline_exhaustion_stage`` (strings),
    ``deadline_exhausted`` (boolean), and ``duration_ms``, ``attempt``,
    ``revision``, ``revisions``, ``technical_retries``, ``http_status``,
    ``count``, ``deadline_budget_ms``, ``remaining_budget_ms`` (non-negative
    integers).  All other arguments are dropped, which is what prevents
    accidental leakage of keys, prompts, evidence, or model responses.
    Instrumentation is never allowed to break the request it measures.
    """
    try:
        record_fields: dict[str, Any] = {}
        for name, value in (("stage", stage), *fields.items()):
            if name not in _ALLOWED_FIELDS:
                continue
            if name in _TEXT_FIELDS:
                cleaned = _clean_text(value)
                if cleaned is not None:
                    record_fields[name] = cleaned
            elif name in _BOOL_FIELDS:
                if isinstance(value, bool):
                    record_fields[name] = value
            else:
                cleaned_int = _clean_int(value, _INT_FIELDS[name])
                if cleaned_int is not None:
                    record_fields[name] = cleaned_int
        if "stage" not in record_fields:
            return
        # Request-scoped correlation id: privacy-safe (random, content-free)
        # and stable across retries within a single pipeline request.  Absent
        # outside a request, so standalone metrics calls are unchanged.
        correlation_id = _CORRELATION_ID.get()
        if correlation_id is not None:
            cleaned = _clean_text(correlation_id)
            if cleaned is not None:
                record_fields["correlation_id"] = cleaned
        record_fields["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        line = json.dumps(record_fields, sort_keys=True, separators=(",", ":"))
        LOGGER.info("%s", line)
    except Exception:
        return


def get_correlation_id() -> str | None:
    """Return the correlation id for the current request context, if any."""
    return _CORRELATION_ID.get()


def set_correlation_id(correlation_id: str | None) -> contextvars.Token:
    """Set the correlation id for the current request context.

    Returns a token to pass to :func:`reset_correlation_id`.  The id must be
    independent of user content (for example a random UUID hex) and is never
    derived from the topic, API key, evidence, or report.
    """
    return _CORRELATION_ID.set(correlation_id)


def reset_correlation_id(token: contextvars.Token) -> None:
    """Reset the correlation id to its previous value for the current context."""
    _CORRELATION_ID.reset(token)


_installed = False


def install(log_file: str | None = None) -> None:
    """Attach INFO handlers for the metrics logger (idempotent).

    Adds a stderr stream handler and, when ``log_file`` is given, a file
    handler appending one JSON object per line.  Called from ``app.main()``;
    automated tests use ``caplog`` instead and never need it.
    """
    global _installed
    if _installed:
        return
    _installed = True
    LOGGER.setLevel(logging.INFO)
    stream = logging.StreamHandler()
    stream.setLevel(logging.INFO)
    LOGGER.addHandler(stream)
    if log_file:
        directory = os.path.dirname(log_file)
        if directory:
            os.makedirs(directory, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf8")
        file_handler.setLevel(logging.INFO)
        LOGGER.addHandler(file_handler)


def uninstall() -> None:
    """Remove handlers attached by :func:`install` (used by tests)."""
    global _installed
    _installed = False
    LOGGER.setLevel(logging.NOTSET)
    for handler in list(LOGGER.handlers):
        LOGGER.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # pragma: no cover - defensive cleanup
            pass
