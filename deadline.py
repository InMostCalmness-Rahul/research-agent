"""Internal total-pipeline-deadline primitives.

This module is intentionally small and dependency-free (stdlib only).  Both
``pipeline.py`` and ``research.py`` import it, which avoids a circular import
while letting retrieval and model stages share one internal deadline signal.

``PipelineDeadlineExhausted`` is distinct from:
- ordinary stage/retrieval ``TimeoutError`` / ``asyncio.TimeoutError``;
- ``agents.AgentTimeoutError`` (provider/HTTPX timeout);
- external ``asyncio.CancelledError``.

Timeout attribution uses ``asyncio.timeout`` / ``asyncio.timeout_at`` context
managers and their ``expired()`` state rather than checking the clock after a
``TimeoutError``.  A ``TimeoutError`` raised inside the awaited operation
itself is therefore neither treated as a stage timeout nor as deadline
exhaustion: it propagates unchanged.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable


class PipelineDeadlineExhausted(Exception):
    """Internal signal that the total pipeline execution deadline expired.

    ``stage`` is the bounded name of the retrieval/model operation that could
    not start or could not complete before the deadline.  ``evidence`` may
    carry validated partial evidence collected by ``research.research()`` so
    the pipeline can return it in the terminal ``failed`` response.
    """

    def __init__(
        self,
        stage: str,
        *,
        evidence: list[dict[str, Any]] | None = None,
    ) -> None:
        self.stage = stage
        self.evidence = evidence
        super().__init__(f"Pipeline deadline exhausted during {stage}.")


def remaining_seconds(deadline_at: float | None) -> float | None:
    """Return seconds left before ``deadline_at``, or ``None`` if disabled."""
    if deadline_at is None:
        return None
    return deadline_at - time.perf_counter()


def ensure_remaining(deadline_at: float | None, stage: str) -> float | None:
    """Raise ``PipelineDeadlineExhausted`` if the deadline has already expired.

    Returns the remaining budget in seconds (or ``None`` when no deadline is
    configured).  Calling this before an operation guarantees no new operation
    starts after the logical deadline.
    """
    remaining = remaining_seconds(deadline_at)
    if remaining is not None and remaining <= 0:
        raise PipelineDeadlineExhausted(stage)
    return remaining


async def await_with_limits(
    factory: Callable[[], Awaitable[Any]],
    *,
    stage: str,
    timeout: float | None = None,
    deadline_at: float | None = None,
) -> Any:
    """Await ``factory()`` bounded by an optional stage timeout and deadline.

    ``factory`` is called only after the pre-operation deadline check so no
    coroutine is created when the deadline has already expired.

    Classification rules:
    - Deadline already expired before start -> ``PipelineDeadlineExhausted``.
    - Job deadline context expired (``job_cm.expired()``) -> deadline error.
    - Stage timeout context expired when its timeout was capped by the
      remaining deadline budget -> deadline error.
    - Stage timeout context expired with a shorter standalone timeout ->
      ordinary ``TimeoutError`` (existing timeout retry budget).
    - ``TimeoutError`` raised inside ``factory()`` -> propagated unchanged
      (not attributed to either timeout context).
    - External ``asyncio.CancelledError`` -> always propagated.

    After a successful return the logical deadline is checked again: a result
    that arrives after the deadline (for example from cancellation-resistant
    async work) is discarded and replaced by ``PipelineDeadlineExhausted``.
    A stage-timeout context that expired on a late return is likewise enforced:
    when the deadline is bound to the job this raises
    ``PipelineDeadlineExhausted``; otherwise it raises an ordinary
    ``TimeoutError`` so the caller's timeout-retry budget handles it.
    """
    remaining = remaining_seconds(deadline_at)
    if remaining is not None and remaining <= 0:
        raise PipelineDeadlineExhausted(stage)

    if deadline_at is None:
        if timeout is None:
            return await factory()
        async with asyncio.timeout(timeout):
            return await factory()

    deadline_binding = False
    if timeout is None or remaining <= timeout:
        effective_timeout: float | None = remaining
        deadline_binding = True
    else:
        effective_timeout = timeout

    loop = asyncio.get_running_loop()
    job_context = asyncio.timeout_at(loop.time() + remaining)
    # ``job_cm`` is assigned on entry; initialise for type checkers.
    job_cm = None
    try:
        async with job_context as job_cm:
            if effective_timeout is None:
                result = await factory()
            else:
                try:
                    async with asyncio.timeout(effective_timeout) as stage_cm:
                        result = await factory()
                except TimeoutError:
                    if stage_cm.expired() and deadline_binding:
                        raise PipelineDeadlineExhausted(stage)
                    raise
                # A cancellation-resistant coroutine may swallow the
                # stage-timeout cancellation and return a late result.
                # The stage timeout must still be enforced.
                if stage_cm.expired():
                    if deadline_binding:
                        raise PipelineDeadlineExhausted(stage)
                    raise TimeoutError(f"{stage} stage timeout exceeded")
            # Logical deadline: discard a result that arrives after expiry.
            # ``job_cm.expired()`` also catches a cancellation-resistant
            # coroutine that swallowed cancellation and returned a late value.
            if job_cm.expired() or remaining_seconds(deadline_at) <= 0:
                raise PipelineDeadlineExhausted(stage)
            return result
    except TimeoutError:
        if job_cm is not None and job_cm.expired():
            raise PipelineDeadlineExhausted(stage)
        raise


__all__ = [
    "PipelineDeadlineExhausted",
    "await_with_limits",
    "ensure_remaining",
    "remaining_seconds",
]
