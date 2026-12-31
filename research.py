"""In-process evidence retrieval through the existing Tiffin engine.

The default Tiffin functions use ``server.app.state.fetcher``, which is created
by the FastAPI lifespan.  Call this module from inside that lifespan (the
``/research`` route does), or enter ``app.router.lifespan_context(app)`` when
running standalone.  This module never creates its own fetcher and does not
use the network on its own; tests inject fake Tiffin functions.
"""
from __future__ import annotations

import asyncio
import math
import time
from typing import Any, Awaitable, Callable

import deadline
import fetch
import metrics
import server

FIND_TIMEOUT = 19.0
INSPECT_TIMEOUT = 58.0
OPEN_TIMEOUT = 58.0
# Global budget for /open attempts beyond the guaranteed first slice per page.
MAX_OPEN_SLICES = 6
MAX_FIND_RESULTS = 3

AsyncCall = Callable[[dict[str, Any]], Awaitable[Any]]

__all__ = [
    "FIND_TIMEOUT",
    "INSPECT_TIMEOUT",
    "OPEN_TIMEOUT",
    "MAX_OPEN_SLICES",
    "research",
]


async def _call(
    fn: AsyncCall,
    body: dict[str, Any],
    timeout: float,
    stage: str,
    *,
    deadline_at: float | None = None,
) -> Any:
    """Run one Tiffin call with its own timeout; failures become no result.

    When ``deadline_at`` is given, the operation is additionally bounded by
    the remaining total-pipeline budget and never receives a timeout longer
    than that remaining budget.  Total-deadline exhaustion propagates as
    ``deadline.PipelineDeadlineExhausted`` (never as an ordinary timeout or
    skipped result) so the pipeline can terminate as ``failed`` while keeping
    partial evidence.  Ordinary Tiffin failures and timeouts still become
    ``None``.

    Records the stage duration and outcome through ``metrics``.  Only the
    stage name, duration, and a bounded status label are logged - never the
    URL, query, or reply content.
    """
    started = time.perf_counter()
    try:
        result = await deadline.await_with_limits(
            lambda: fn(body),
            stage=stage,
            timeout=timeout,
            deadline_at=deadline_at,
        )
    except deadline.PipelineDeadlineExhausted:
        metrics.record(
            stage=stage,
            duration_ms=metrics.elapsed_ms(started),
            status="deadline_exhausted",
        )
        raise
    except asyncio.TimeoutError:
        metrics.record(
            stage=stage, duration_ms=metrics.elapsed_ms(started), status="timeout"
        )
        return None
    except (server.Fail, fetch.Blocked):
        metrics.record(
            stage=stage, duration_ms=metrics.elapsed_ms(started), status="blocked"
        )
        return None
    except Exception:
        metrics.record(
            stage=stage, duration_ms=metrics.elapsed_ms(started), status="error"
        )
        return None
    if isinstance(result, dict) and "error" in result:
        status = "provider_error"
    elif result is None:
        status = "empty"
    else:
        status = "ok"
    metrics.record(
        stage=stage, duration_ms=metrics.elapsed_ms(started), status=status
    )
    return result


def _non_empty_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _number(value: Any) -> int | float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def _merge_warnings(*groups: list[dict[str, str]]) -> list[dict[str, str]]:
    merged: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        for item in group:
            key = (item["code"], item["detail"])
            if key in seen:
                continue
            seen.add(key)
            merged.append({"code": item["code"], "detail": item["detail"]})
    return merged


def _warnings(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    valid = [
        {"code": item["code"], "detail": item["detail"]}
        for item in value
        if isinstance(item, dict)
        and isinstance(item.get("code"), str)
        and isinstance(item.get("detail"), str)
    ]
    return _merge_warnings(valid)


def _page(result: Any) -> dict[str, Any] | None:
    """Keep only complete /find metadata; malformed pages are skipped."""
    if not isinstance(result, dict):
        return None
    url = _non_empty_string(result.get("url"))
    title = result.get("title")
    trust = _number(result.get("trust"))
    if url is None or not isinstance(title, str) or trust is None:
        return None
    return {
        "url": url.strip(),
        "title": title,
        "date": _non_empty_string(result.get("date")),
        "trust": trust,
    }


def _slice_ids(outline: Any) -> list[str]:
    """Return valid, unique slice ids in outline order."""
    if not isinstance(outline, list):
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for entry in outline:
        if not isinstance(entry, dict):
            continue
        slice_id = _non_empty_string(entry.get("slice_id"))
        if slice_id is None:
            continue
        slice_id = slice_id.strip()
        if slice_id in seen:
            continue
        seen.add(slice_id)
        ids.append(slice_id)
    return ids


async def research(
    topic: str,
    *,
    find_fn: AsyncCall | None = None,
    inspect_fn: AsyncCall | None = None,
    open_fn: AsyncCall | None = None,
    find_timeout: float = FIND_TIMEOUT,
    inspect_timeout: float = INSPECT_TIMEOUT,
    open_timeout: float = OPEN_TIMEOUT,
    max_open_slices: int = MAX_OPEN_SLICES,
    deadline_at: float | None = None,
) -> list[dict[str, Any]]:
    """Collect opened-slice evidence for ``topic``.

    ``find_fn``, ``inspect_fn`` and ``open_fn`` default to the existing
    ``server.do_find``, ``server.do_inspect`` and ``server.do_open`` functions.
    Fakes can be injected without a fetcher or network.  Returns ``[]`` when
    no evidence with text could be obtained.

    ``max_open_slices`` is a global budget for extra /open attempts beyond each
    inspected page's guaranteed first slice.  Every extra attempt counts,
    whether it succeeds, fails, times out, or returns malformed content.

    ``deadline_at`` is an optional absolute ``time.perf_counter()`` deadline
    propagated from ``pipeline.run_pipeline()``.  Before each find/inspect/open
    operation the remaining budget is checked; the operation's timeout is
    capped at the remaining budget, and no operation starts after expiry.
    Expiry raises ``deadline.PipelineDeadlineExhausted`` with the evidence
    opened so far attached as ``.evidence`` (deterministic ``e1``, ``e2``, ...
    IDs preserved).  ``None`` preserves the previous per-call behaviour.
    """
    if not isinstance(topic, str) or not topic.strip():
        return []
    query = topic.strip()
    find_call = find_fn or server.do_find
    inspect_call = inspect_fn or server.do_inspect
    open_call = open_fn or server.do_open
    started = time.perf_counter()

    def _finish(result: list[dict[str, Any]]) -> list[dict[str, Any]]:
        metrics.record(
            stage="research",
            duration_ms=metrics.elapsed_ms(started),
            status="ok" if result else "no_evidence",
            count=len(result),
        )
        return result

    evidence: list[dict[str, Any]] = []
    try:
        find_reply = await _call(
            find_call,
            {"query": query},
            find_timeout,
            stage="find",
            deadline_at=deadline_at,
        )
        if not isinstance(find_reply, dict) or "error" in find_reply:
            return _finish([])
        raw_results = find_reply.get("results")
        if not isinstance(raw_results, list):
            return _finish([])

        pages = []
        for raw in raw_results:
            page = _page(raw)
            if page is not None:
                pages.append(page)
                if len(pages) >= MAX_FIND_RESULTS:
                    break

        open_attempts = 0
        first_slice_attempts = 0
        for page in pages:
            inspect_reply = await _call(
                inspect_call,
                {"url": page["url"], "query": query},
                inspect_timeout,
                stage="inspect",
                deadline_at=deadline_at,
            )
            if not isinstance(inspect_reply, dict) or "error" in inspect_reply:
                continue
            slice_ids = _slice_ids(inspect_reply.get("outline"))
            if not slice_ids:
                continue
            inspect_warnings = _warnings(inspect_reply.get("warnings"))

            for index, slice_id in enumerate(slice_ids):
                first_slice = index == 0
                # The first valid slice of every inspected page is always
                # attempted.  Every other /open call consumes the global
                # extra-slice budget, regardless of whether the call succeeds
                # or fails.
                if (
                    not first_slice
                    and open_attempts - first_slice_attempts >= max_open_slices
                ):
                    break
                open_attempts += 1
                if first_slice:
                    first_slice_attempts += 1
                open_reply = await _call(
                    open_call,
                    {"url": page["url"], "slice_id": slice_id},
                    open_timeout,
                    stage="open",
                    deadline_at=deadline_at,
                )
                if not isinstance(open_reply, dict) or "error" in open_reply:
                    continue
                content = open_reply.get("content")
                if not isinstance(content, str) or not content.strip():
                    continue
                opened_date = _non_empty_string(open_reply.get("date"))
                evidence.append(
                    {
                        "id": f"e{len(evidence) + 1}",
                        "url": page["url"],
                        "title": page["title"],
                        "date": (
                            opened_date
                            if opened_date is not None
                            else page["date"]
                        ),
                        "trust": page["trust"],
                        "warnings": _merge_warnings(
                            inspect_warnings,
                            _warnings(open_reply.get("warnings")),
                        ),
                        "text": content,
                    }
                )
        return _finish(evidence)
    except deadline.PipelineDeadlineExhausted as exc:
        exc.evidence = list(evidence)
        metrics.record(
            stage="research",
            duration_ms=metrics.elapsed_ms(started),
            status="deadline_exhausted",
            count=len(evidence),
        )
        raise
