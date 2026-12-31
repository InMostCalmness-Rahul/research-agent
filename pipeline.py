"""Orchestration pipeline for research-agent.

Runs evidence retrieval through ``research.py``, generates a report with
``agents.summarize()``, validates and sanitizes it programmatically, evaluates
valid reports with ``agents.evaluate()``, and performs at most two revisions
after the initial report.

``run_pipeline()`` returns the exact public ``/research`` response shape:

``{"status": "approved" | "failed" | "no_evidence", "topic": str,
"report": dict | None, "evidence": list[dict], "evaluation": dict | None}``.

Evidence is passed to OpenRouter when summarization or evaluation is called.
The no-evidence path never calls a model.  All retrieved content remains
untrusted data; programmatic validation in this module is authoritative.

Synchronous ``summarize`` and ``evaluate`` callables (including the default
OpenRouter-backed functions in ``agents.py``) are executed in worker threads via
``asyncio.to_thread()`` so they do not block the FastAPI event loop.  Timing
out or cancelling ``run_pipeline()`` stops awaiting on the event loop; it
cannot forcibly terminate an already-running synchronous worker thread.

``run_pipeline()`` also creates one absolute monotonic total-pipeline
deadline at entry (``TOTAL_JOB_DEADLINE`` by default, covering research
retrieval, summarization, evaluation, semantic revisions, and technical
retries).  It is request-local and never reset between stages.  Expiry stops
all further work and returns terminal ``failed`` (never ``approved`` or
``no_evidence``) while preserving valid partial evidence and any valid
sanitized report already produced.  External ``asyncio.CancelledError`` always
propagates and is never converted to a deadline failure or recorded as
deadline exhaustion.  This is a logical deadline: cancellation-resistant
coroutines and synchronous ``asyncio.to_thread()`` workers cannot be forcibly
terminated, so hard wall-clock return is not guaranteed.
"""
from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from typing import Any, Awaitable, Callable

import agents
import deadline
import metrics
import research

MAX_REVISIONS = 2
MAX_ATTEMPTS = MAX_REVISIONS + 1
SUMMARIZE_TIMEOUT = 60.0
EVALUATE_TIMEOUT = 60.0
# Total wall-clock budget for one pipeline execution, starting when
# run_pipeline() begins (after FastAPI request validation) and covering
# retrieval, summarization, evaluation, revisions, and technical retries.
# Tunable via the ``total_deadline`` keyword argument; ``None`` disables it.
# The default is chosen from observed live metrics: the slowest recorded
# pipeline run was 132.6 s (research + three slow free-model calls), so 240 s
# leaves headroom for a legitimate multi-attempt run while bounding worst-case
# cumulative retries and stage waits.
TOTAL_JOB_DEADLINE = 240.0
# A stage timeout is not a content defect: immediately repeating the same
# request is unlikely to succeed and would burn the whole revision budget
# (one live run spent all three attempts on summarizer timeouts).  At most
# one timeout-triggered retry is allowed per request; a second timeout ends
# the request as failed with the revisions actually performed.  Ordinary
# (non-timeout) failures keep the full MAX_REVISIONS budget.
MAX_TIMEOUT_RETRIES = 1
# A response with finish_reason "length" whose content is empty/non-string
# OR whose content is non-empty but cannot be parsed as JSON is a token-limit
# truncation artifact of the routed provider/model, not a content defect.
# Repeating the same stage call (same inputs) can land on a different free
# model, so it gets its own bounded retry budget separate from semantic
# revisions: at most one length-triggered retry per request (summarizer and
# evaluator share it); a second such response ends the request as failed with
# the revisions actually performed.  Other invalid responses (for example
# content_not_json with a finish_reason other than "length") keep the full
# revision budget.
MAX_LENGTH_RETRIES = 1
# Narrowly scoped categories eligible for the length retry above.  Both must
# also carry normalized finish_reason "length"; content_not_json on its own
# is not a token-limit truncation.
_LENGTH_TRUNCATION_CATEGORIES = frozenset(
    {"empty_or_non_string_content", "content_not_json"}
)

ResearchCall = Callable[..., Awaitable[Any]]
SummarizeCall = Callable[
    [str, list[dict[str, Any]], agents.RevisionFeedback | None], Any
]
EvaluateCall = Callable[[str, list[dict[str, Any]], dict[str, Any]], Any]

__all__ = [
    "MAX_REVISIONS",
    "MAX_ATTEMPTS",
    "MAX_TIMEOUT_RETRIES",
    "MAX_LENGTH_RETRIES",
    "SUMMARIZE_TIMEOUT",
    "EVALUATE_TIMEOUT",
    "TOTAL_JOB_DEADLINE",
    "run_pipeline",
]


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _accepts_deadline_argument(fn: Callable[..., Any]) -> bool:
    """True when ``fn`` can receive the request-local ``deadline_at`` kwarg.

    Existing injected research fakes with a plain ``(topic)`` signature keep
    working: the pipeline bounds them with its own deadline context instead of
    passing the keyword argument.
    """
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if parameter.name == "deadline_at" and parameter.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def _deadline_evidence(raw: Any) -> list[dict[str, Any]]:
    """Validate partial evidence carried by a deadline signal.

    Keeps only well-formed evidence items (with their deterministic IDs), so a
    malformed item can never reach the public response or a model call.
    """
    if not isinstance(raw, list) or not raw:
        return []
    if _evidence_lookup(raw) is not None:
        return list(raw)
    valid: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if not _is_non_empty_string(item_id):
            continue
        clean_id = item_id.strip()
        if clean_id in seen or _evidence_lookup([item]) is None:
            continue
        seen.add(clean_id)
        valid.append(item)
    return valid


def _deadline_feedback(stage: str) -> str:
    """Safe public feedback for total-deadline exhaustion (no request content)."""
    labels = {
        "find": "evidence search",
        "inspect": "evidence inspection",
        "open": "evidence opening",
        "research": "evidence retrieval",
        "summarize": "summarization",
        "evaluate": "evaluation",
    }
    label = labels.get(stage, "pipeline execution")
    return (
        f"Total pipeline deadline exceeded during {label}. "
        "No further retrieval, retries, or revisions were attempted."
    )


def _no_evidence_response(topic: str) -> dict[str, Any]:
    return {
        "status": "no_evidence",
        "topic": topic,
        "report": None,
        "evidence": [],
        "evaluation": None,
    }


def _evidence_lookup(evidence: list[Any]) -> dict[str, dict[str, Any]] | None:
    """Validate evidence using ``agents.prepare_evidence`` and return its lookup.

    Returns ``None`` when the evidence list is malformed, empty, or contains
    duplicate IDs so the pipeline treats ambiguous/unusable evidence as
    ``no_evidence`` without calling any model.
    """
    try:
        _, lookup = agents.prepare_evidence(evidence)
    except agents.AgentInputError:
        return None
    return lookup


def _validate_and_sanitize_report(
    raw_report: Any,
    evidence_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, agents.RevisionFeedback | None]:
    """Delegate report validation/sanitization to the single shared helper."""
    sanitized, _, feedback = agents.validate_and_sanitize_report(
        raw_report, evidence_by_id, allow_partial=True
    )
    return sanitized, feedback


def _safe_agent_error_feedback(stage: str, exc: agents.AgentError) -> str:
    """Describe an agent failure without exposing arbitrary exception text."""
    code = getattr(exc, "code", None)
    code_text = code if isinstance(code, str) and code.strip() else "agent_error"
    safe_messages = {
        "configuration_error": "OpenRouter configuration is missing or invalid.",
        "authentication_error": "OpenRouter authentication failed. Check OPENROUTER_API_KEY.",
        "permission_error": "OpenRouter denied access or permissions.",
        "payment_required": "OpenRouter reported insufficient credits or payment required.",
        "model_unavailable": "The configured OpenRouter model or provider is unavailable.",
        "context_length": "The OpenRouter request exceeded the model context limit.",
        "invalid_input": "The request input was rejected.",
        "api_error": "The OpenRouter API request failed.",
        "rate_limit": "The OpenRouter API rate limit was exceeded.",
        "timeout": "The OpenRouter API request timed out.",
        "invalid_response": "The model response was malformed or invalid.",
        "invalid_report": "The model report failed validation.",
    }
    message = safe_messages.get(code_text, f"{stage} failed.")
    return f"{stage} error ({code_text}): {message}"


def _error_feedback(stage: str, exc: Exception) -> str:
    if isinstance(exc, agents.AgentError):
        return _safe_agent_error_feedback(stage, exc)
    if isinstance(exc, TimeoutError):
        return (
            f"{stage} error (timeout): The {stage.lower()} request timed out."
        )
    return (
        f"{stage} failed with an unexpected error "
        f"({type(exc).__name__})."
    )


def _is_timeout_error(exc: BaseException) -> bool:
    """True for outer ``wait_for`` timeouts and OpenRouter timeout errors.

    ``asyncio.wait_for`` raises the builtin ``TimeoutError``; ``agents``
    raises ``AgentTimeoutError`` (``code == "timeout"``) for httpx timeouts,
    HTTP 408/504, and the total request deadline.  Both count as timeouts
    for the retry policy.
    """
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, agents.AgentError) and exc.code == "timeout"


def _is_length_truncation(exc: BaseException) -> bool:
    """True for an HTTP 200 reply truncated at the token limit.

    Matches ``AgentResponseError`` with code ``invalid_response``, normalized
    provider ``finish_reason`` of ``length``, and diagnostic category either
    ``empty_or_non_string_content`` (empty/non-string content) or
    ``content_not_json`` (non-empty content that is not valid JSON).  Both are
    provider/routing truncation artifacts (for example reasoning models
    consuming the completion budget) rather than semantic report defects, so
    the pipeline retries the same stage call once outside the semantic
    revision budget.  ``content_not_json`` with any other ``finish_reason`` is
    not classified as truncation.
    """
    if not isinstance(exc, agents.AgentResponseError):
        return False
    if exc.code != "invalid_response":
        return False
    if getattr(exc, "finish_reason", None) != "length":
        return False
    return getattr(exc, "category", None) in _LENGTH_TRUNCATION_CATEGORIES


def _stage_status(exc: BaseException) -> str:
    """Map a stage exception to a bounded metrics status label."""
    if _is_timeout_error(exc):
        return "timeout"
    if isinstance(exc, agents.AgentError):
        code = exc.code
        if isinstance(code, str) and code.strip():
            return code
    return "error"


def _finish(
    response: dict[str, Any],
    started: float,
    *,
    deadline_exhausted: bool = False,
    deadline_stage: str | None = None,
    deadline_budget_ms: int | None = None,
    remaining_budget_ms: int | None = None,
) -> dict[str, Any]:
    """Record whole-request duration/status metrics and return ``response``."""
    evaluation = response.get("evaluation")
    revisions = evaluation.get("revisions") if isinstance(evaluation, dict) else None
    deadline_fields: dict[str, Any] = {}
    if deadline_budget_ms is not None:
        deadline_fields["deadline_exhausted"] = bool(deadline_exhausted)
        deadline_fields["deadline_budget_ms"] = deadline_budget_ms
    elif deadline_exhausted:
        deadline_fields["deadline_exhausted"] = True
    if deadline_exhausted:
        if deadline_stage is not None:
            deadline_fields["deadline_exhaustion_stage"] = deadline_stage
        if remaining_budget_ms is not None:
            deadline_fields["remaining_budget_ms"] = remaining_budget_ms
    metrics.record(
        stage="pipeline",
        duration_ms=metrics.elapsed_ms(started),
        status=response.get("status"),
        revisions=revisions,
        **deadline_fields,
    )
    return response


async def _run_stage(
    fn: Callable[..., Any],
    *args: Any,
    timeout: float | None = None,
    deadline_at: float | None = None,
    stage: str = "stage",
) -> Any:
    """Run a sync stage off the event loop, or await an async one.

    The optional total-pipeline ``deadline_at`` bounds the stage in addition to
    its own ``timeout`` and stops the stage from starting after expiry.
    Deadline exhaustion raises ``deadline.PipelineDeadlineExhausted``; an
    ordinary stage timeout still raises ``TimeoutError``.  Timing out or
    cancelling stops awaiting the coroutine on the event loop; it cannot
    forcibly terminate an already-running synchronous thread.
    """

    async def _invoke() -> Any:
        if inspect.iscoroutinefunction(fn):
            return await fn(*args)
        result = await asyncio.to_thread(fn, *args)
        if inspect.isawaitable(result):
            return await result
        return result

    return await deadline.await_with_limits(
        _invoke,
        stage=stage,
        timeout=timeout,
        deadline_at=deadline_at,
    )


class _MalformedEvaluation(Exception):
    """Internal marker for an unusable evaluator response payload."""

    def __init__(self, issues: list[str]) -> None:
        self.issues = issues
        super().__init__(" ".join(issues))


def _parse_evaluator_response(raw: Any) -> tuple[str, str, list[str]]:
    """Validate the public evaluator result shape before respecting it."""
    if not isinstance(raw, dict):
        raise _MalformedEvaluation(["Evaluator returned a non-object response."])

    status = raw.get("status")
    if status not in {"approved", "needs_revision", "failed"}:
        raise _MalformedEvaluation(["Evaluator returned an invalid or missing status."])

    feedback = raw.get("feedback")
    if not _is_non_empty_string(feedback):
        raise _MalformedEvaluation(["Evaluator returned missing or invalid feedback."])

    raw_issues = raw.get("issues")
    if not isinstance(raw_issues, list) or not all(
        _is_non_empty_string(item) for item in raw_issues
    ):
        raise _MalformedEvaluation(
            ["Evaluator issues must be a list of non-empty strings."]
        )

    issues = [item.strip() for item in raw_issues]
    if status == "approved" and issues:
        raise _MalformedEvaluation(
            ["Evaluator returned approved with unresolved issues."]
        )
    return status, feedback.strip(), issues


def _combine_revision_feedback(*parts: Any) -> agents.RevisionFeedback | None:
    try:
        return agents.combine_revision_feedback(*parts)
    except agents.AgentInputError:
        return agents.combine_revision_feedback(
            {"errors": ["Malformed revision feedback was omitted."]}
        )


def _validation_revision_feedback(
    feedback: Any, fallback: str
) -> agents.RevisionFeedback | None:
    if isinstance(feedback, str):
        source: Any = {"validation": [feedback]}
    elif feedback is None:
        source = {"errors": [fallback]}
    else:
        source = feedback
    return _combine_revision_feedback(source)


def _approved_response(
    topic: str,
    evidence: list[dict[str, Any]],
    report: dict[str, Any],
    feedback: str,
    revisions: int,
) -> dict[str, Any]:
    return {
        "status": "approved",
        "topic": topic,
        "report": report,
        "evidence": evidence,
        "evaluation": {
            "status": "approved",
            "feedback": feedback,
            "revisions": revisions,
        },
    }


def _failed_response(
    topic: str,
    evidence: list[dict[str, Any]],
    report: dict[str, Any] | None,
    feedback: str,
    revisions: int,
) -> dict[str, Any]:
    return {
        "status": "failed",
        "topic": topic,
        "report": report,
        "evidence": evidence,
        "evaluation": {
            "status": "failed",
            "feedback": feedback,
            "revisions": revisions,
        },
    }


async def run_pipeline(
    topic: str,
    *,
    research_fn: ResearchCall | None = None,
    summarize_fn: SummarizeCall | None = None,
    evaluate_fn: EvaluateCall | None = None,
    summarize_timeout: float | None = SUMMARIZE_TIMEOUT,
    evaluate_timeout: float | None = EVALUATE_TIMEOUT,
    total_deadline: float | None = TOTAL_JOB_DEADLINE,
) -> dict[str, Any]:
    """Run research, summarization, validation, evaluation, and revisions.

    Defaults are resolved at call time so tests can inject fakes or patch the
    underlying modules without network access.  Synchronous summarize/evaluate
    callables run off the event loop via ``asyncio.to_thread()``; async
    callables are awaited directly.  Optional ``summarize_timeout`` and
    ``evaluate_timeout`` bound how long the event loop waits for each attempt
    (``None`` disables the wait timeout).

    At most ``MAX_REVISIONS`` (2) revisions are attempted after the initial
    report, for at most three summarization attempts and three evaluation
    calls.  Ordinary failures always use that full budget.  Two transient
    provider failure classes have separate bounded retry budgets: stage
    timeouts get ``MAX_TIMEOUT_RETRIES`` (1) retry per request, and
    ``finish_reason="length"`` truncation responses (empty/non-string content
    or non-empty content that fails JSON parsing) get ``MAX_LENGTH_RETRIES``
    (1) retry per request; the retry repeats the identical stage call without
    consuming a revision or adding semantic feedback.  Summarizer and
    evaluator share each budget, a second failure in the same class ends the
    request as ``failed`` with the revisions actually performed (and the
    current attempt's sanitized report, or ``None`` when summarization
    failed), and neither a timeout nor a token-limit truncation ever produces
    approval.

    ``total_deadline`` is one absolute monotonic budget (seconds; default
    ``TOTAL_JOB_DEADLINE``) created once when this function begins and shared
    by retrieval, summarization, evaluation, revisions, and technical retries.
    It is never reset.  When it expires, no further operation/retry/revision
    starts and the request ends as terminal ``failed`` with valid partial
    evidence and any valid sanitized report already produced (never
    ``approved``).  It does not consume the timeout or length retry budgets and
    is never returned as ``no_evidence``.  ``None`` disables the total
    deadline.  This is a logical deadline: cancellation-resistant coroutines
    and synchronous worker threads cannot be forcibly terminated, so a hard
    wall-clock return is not guaranteed.
    Recoverable failures, timeouts, truncations, and deadline exhaustion never
    escape as exceptions; ``asyncio.CancelledError`` always propagates and is
    never converted into a deadline failure or recorded as deadline
    exhaustion.  Stage durations and bounded deadline fields are recorded
    through ``metrics`` without request content.
    """
    if not _is_non_empty_string(topic):
        raise ValueError("'topic' must be a non-empty string.")
    clean_topic = topic.strip()
    started = time.perf_counter()
    if total_deadline is None:
        job_deadline: float | None = None
        deadline_budget_ms: int | None = None
    else:
        job_deadline = started + total_deadline
        deadline_budget_ms = max(0, round(total_deadline * 1000))

    # Request-scoped correlation id: random (content- and key-free), generated
    # independently for each pipeline request, stable across retries within it,
    # and only ever written to metrics records - never to API responses.
    # asyncio tasks isolate contextvars, so concurrent requests never share it.
    metrics.set_correlation_id(uuid.uuid4().hex)

    research_call = research_fn or research.research
    summarize_call = summarize_fn or agents.summarize
    evaluate_call = evaluate_fn or agents.evaluate
    state: dict[str, Any] = {
        "evidence": [],
        "last_report": None,
        "revisions": 0,
    }

    try:
        return await _run_pipeline_stages(
            clean_topic,
            started=started,
            job_deadline=job_deadline,
            deadline_budget_ms=deadline_budget_ms,
            research_call=research_call,
            summarize_call=summarize_call,
            evaluate_call=evaluate_call,
            summarize_timeout=summarize_timeout,
            evaluate_timeout=evaluate_timeout,
            state=state,
        )
    except asyncio.CancelledError:
        # External cancellation always propagates; never a failed response and
        # never a deadline metric.
        raise
    except deadline.PipelineDeadlineExhausted as exc:
        # Retrieval attaches its partial evidence to the exception.  Model
        # stages leave it unset, so keep the already-validated evidence from
        # the request state instead of dropping it.
        raw_evidence = exc.evidence if exc.evidence is not None else state.get("evidence")
        evidence = _deadline_evidence(raw_evidence)
        feedback = _deadline_feedback(exc.stage)
        last_report = state.get("last_report")
        if not isinstance(last_report, dict):
            last_report = None
        revisions = state.get("revisions")
        if not isinstance(revisions, int) or isinstance(revisions, bool):
            revisions = 0
        revisions = min(max(revisions, 0), MAX_REVISIONS)
        response = _failed_response(
            clean_topic,
            evidence,
            last_report,
            feedback,
            revisions,
        )
        remaining_budget_ms = None
        if job_deadline is not None:
            remaining_budget_ms = max(
                0, round((job_deadline - time.perf_counter()) * 1000)
            )
        return _finish(
            response,
            started,
            deadline_exhausted=True,
            deadline_stage=exc.stage,
            deadline_budget_ms=deadline_budget_ms,
            remaining_budget_ms=remaining_budget_ms,
        )


async def _run_pipeline_stages(
    clean_topic: str,
    *,
    started: float,
    job_deadline: float | None,
    deadline_budget_ms: int | None,
    research_call: ResearchCall,
    summarize_call: SummarizeCall,
    evaluate_call: EvaluateCall,
    summarize_timeout: float | None,
    evaluate_timeout: float | None,
    state: dict[str, Any],
) -> dict[str, Any]:
    """Execute retrieval and the bounded model loop for ``run_pipeline``."""

    def finish(response: dict[str, Any]) -> dict[str, Any]:
        return _finish(response, started, deadline_budget_ms=deadline_budget_ms)

    # Do not start retrieval after the logical deadline has expired.
    deadline.ensure_remaining(job_deadline, "find")
    try:
        if _accepts_deadline_argument(research_call):
            evidence_result = await research_call(
                clean_topic, deadline_at=job_deadline
            )
        else:
            evidence_result = await deadline.await_with_limits(
                lambda: research_call(clean_topic),
                stage="find",
                timeout=None,
                deadline_at=job_deadline,
            )
    except deadline.PipelineDeadlineExhausted:
        raise
    except asyncio.CancelledError:
        raise
    except Exception:
        return finish(_no_evidence_response(clean_topic))
    if not isinstance(evidence_result, list) or not evidence_result:
        return finish(_no_evidence_response(clean_topic))

    evidence = list(evidence_result)
    evidence_by_id = _evidence_lookup(evidence)
    if not evidence_by_id:
        return finish(_no_evidence_response(clean_topic))
    state["evidence"] = evidence
    deadline.ensure_remaining(job_deadline, "summarize")

    last_report: dict[str, Any] | None = None
    last_feedback: str | None = None
    revision_feedback: agents.RevisionFeedback | None = None
    timeout_retries = 0
    length_retries = 0
    summarize_technical_retries = 0
    evaluate_technical_retries = 0
    attempt_started = time.perf_counter()
    next_reason: str | None = None

    for attempt in range(MAX_ATTEMPTS):
        revisions = attempt
        if attempt:
            # Never start a semantic revision after the logical deadline.
            deadline.ensure_remaining(job_deadline, "summarize")
        now = time.perf_counter()
        if attempt:
            # A revision is starting: record what triggered it and how long
            # the previous attempt took.
            metrics.record(
                stage="revision",
                revision=attempt,
                reason=next_reason,
                duration_ms=round((now - attempt_started) * 1000),
            )
        state["revisions"] = attempt
        attempt_started = now
        next_reason = None
        validation_feedback: agents.RevisionFeedback | None = None
        last_report = None
        state["last_report"] = None

        sanitized_report: dict[str, Any] | None = None
        retry_attempt = False
        while True:
            stage_started = time.perf_counter()
            try:
                raw_report = await _run_stage(
                    summarize_call,
                    clean_topic,
                    evidence,
                    revision_feedback,
                    timeout=summarize_timeout,
                    deadline_at=job_deadline,
                    stage="summarize",
                )
                metrics.record(
                    stage="summarize",
                    duration_ms=metrics.elapsed_ms(stage_started),
                    attempt=attempt,
                    status="ok",
                    technical_retries=summarize_technical_retries,
                )
            except asyncio.CancelledError:
                raise
            except deadline.PipelineDeadlineExhausted:
                metrics.record(
                    stage="summarize",
                    duration_ms=metrics.elapsed_ms(stage_started),
                    attempt=attempt,
                    status="deadline_exhausted",
                    technical_retries=summarize_technical_retries,
                )
                raise
            except agents.AgentValidationError as exc:
                metrics.record(
                    stage="summarize",
                    duration_ms=metrics.elapsed_ms(stage_started),
                    attempt=attempt,
                    status=exc.code,
                    technical_retries=summarize_technical_retries,
                )
                next_reason = "summarizer_validation"
                candidate = getattr(exc, "sanitized_report", None)
                if candidate is not None:
                    verified, check_issues, _ = agents.validate_and_sanitize_report(
                        candidate, evidence_by_id, allow_partial=False
                    )
                    if not check_issues and verified is not None:
                        sanitized_report = verified
                        validation_feedback = _validation_revision_feedback(
                            getattr(exc, "feedback", None),
                            _error_feedback("Summarizer", exc),
                        )
                if sanitized_report is None:
                    last_report = None
                    revision_feedback = _validation_revision_feedback(
                        getattr(exc, "feedback", None),
                        _error_feedback("Summarizer", exc),
                    )
                    last_feedback = (
                        agents.revision_feedback_text(revision_feedback)
                        or _error_feedback("Summarizer", exc)
                    )
                    retry_attempt = True
                break
            except Exception as exc:
                metrics.record(
                    stage="summarize",
                    duration_ms=metrics.elapsed_ms(stage_started),
                    attempt=attempt,
                    status=_stage_status(exc),
                    # Response-diagnostic category (None for other failures; the
                    # metrics module drops it), so an attempt can be correlated
                    # with the openrouter record without exposing model output.
                    reason=getattr(exc, "category", None),
                    technical_retries=summarize_technical_retries,
                )
                message = _error_feedback("Summarizer", exc)
                last_report = None
                # Never spend a technical retry or start another attempt after
                # the total deadline has expired.
                deadline.ensure_remaining(job_deadline, "summarize")
                if (
                    _is_length_truncation(exc)
                    and length_retries < MAX_LENGTH_RETRIES
                ):
                    # Provider token-limit truncation (empty content or
                    # unparseable truncated JSON), not a content defect:
                    # repeat the identical summarize call once without using a
                    # semantic revision.
                    length_retries += 1
                    summarize_technical_retries += 1
                    continue
                revision_feedback = _combine_revision_feedback(
                    {"errors": [message]}
                )
                last_feedback = (
                    agents.revision_feedback_text(revision_feedback) or message
                )
                if _is_timeout_error(exc):
                    next_reason = "summarizer_timeout"
                    timeout_retries += 1
                    summarize_technical_retries += 1
                    if timeout_retries > MAX_TIMEOUT_RETRIES:
                        return finish(
                            _failed_response(
                                clean_topic,
                                evidence,
                                None,
                                last_feedback,
                                attempt,
                            )
                        )
                elif _is_length_truncation(exc):
                    # The single length retry was already spent: end now with
                    # the revisions actually performed; never approve.
                    return finish(
                        _failed_response(
                            clean_topic,
                            evidence,
                            None,
                            last_feedback,
                            attempt,
                        )
                    )
                else:
                    next_reason = "summarizer_error"
                retry_attempt = True
                break
            else:
                sanitized_report, validation_feedback = (
                    _validate_and_sanitize_report(raw_report, evidence_by_id)
                )
                break

        if retry_attempt:
            continue

        last_report = sanitized_report
        state["last_report"] = sanitized_report

        if sanitized_report is None:
            next_reason = "summarizer_validation"
            revision_feedback = _combine_revision_feedback(
                validation_feedback
                or {
                    "validation": [
                        "Programmatic validation rejected the report."
                    ]
                }
            )
            last_feedback = (
                agents.revision_feedback_text(revision_feedback)
                or "Programmatic validation rejected the report."
            )
            continue

        raw_evaluation: Any = None
        retry_attempt = False
        while True:
            stage_started = time.perf_counter()
            try:
                raw_evaluation = await _run_stage(
                    evaluate_call,
                    clean_topic,
                    evidence,
                    sanitized_report,
                    timeout=evaluate_timeout,
                    deadline_at=job_deadline,
                    stage="evaluate",
                )
                metrics.record(
                    stage="evaluate",
                    duration_ms=metrics.elapsed_ms(stage_started),
                    attempt=attempt,
                    status="ok",
                    technical_retries=evaluate_technical_retries,
                )
            except asyncio.CancelledError:
                raise
            except deadline.PipelineDeadlineExhausted:
                metrics.record(
                    stage="evaluate",
                    duration_ms=metrics.elapsed_ms(stage_started),
                    attempt=attempt,
                    status="deadline_exhausted",
                    technical_retries=evaluate_technical_retries,
                )
                raise
            except Exception as exc:
                metrics.record(
                    stage="evaluate",
                    duration_ms=metrics.elapsed_ms(stage_started),
                    attempt=attempt,
                    status=_stage_status(exc),
                    # Response-diagnostic category (None for other failures; the
                    # metrics module drops it), so an attempt can be correlated
                    # with the openrouter record without exposing model output.
                    reason=getattr(exc, "category", None),
                    technical_retries=evaluate_technical_retries,
                )
                message = _error_feedback("Evaluator", exc)
                # Never spend a technical retry or start another attempt after
                # the total deadline has expired.
                deadline.ensure_remaining(job_deadline, "evaluate")
                if (
                    _is_length_truncation(exc)
                    and length_retries < MAX_LENGTH_RETRIES
                ):
                    # Provider token-limit truncation (empty content or
                    # unparseable truncated JSON), not a semantic verdict:
                    # repeat the identical evaluation once without using a
                    # revision.  The report and prior feedback are unchanged.
                    length_retries += 1
                    evaluate_technical_retries += 1
                    continue
                revision_feedback = _combine_revision_feedback(
                    {"errors": [message]},
                    validation_feedback,
                )
                last_feedback = (
                    agents.revision_feedback_text(revision_feedback) or message
                )
                if _is_timeout_error(exc):
                    next_reason = "evaluator_timeout"
                    timeout_retries += 1
                    evaluate_technical_retries += 1
                    if timeout_retries > MAX_TIMEOUT_RETRIES:
                        return finish(
                            _failed_response(
                                clean_topic,
                                evidence,
                                sanitized_report,
                                last_feedback,
                                attempt,
                            )
                        )
                elif _is_length_truncation(exc):
                    # The single length retry was already spent: end now with
                    # the current attempt's sanitized report; never approve.
                    return finish(
                        _failed_response(
                            clean_topic,
                            evidence,
                            sanitized_report,
                            last_feedback,
                            attempt,
                        )
                    )
                else:
                    next_reason = "evaluator_error"
                retry_attempt = True
                break
            else:
                break

        if retry_attempt:
            continue

        try:
            eval_status, eval_feedback, eval_issues = _parse_evaluator_response(
                raw_evaluation
            )
        except _MalformedEvaluation as exc:
            next_reason = "evaluator_malformed"
            revision_feedback = _combine_revision_feedback(
                {
                    "errors": [
                        "Evaluator returned a malformed or invalid response: "
                        + " ".join(exc.issues)
                    ]
                },
                validation_feedback,
            )
            last_feedback = (
                agents.revision_feedback_text(revision_feedback)
                or "Evaluator returned a malformed or invalid response."
            )
            continue

        if eval_status == "approved":
            # Do not approve if the logical deadline expired while handling
            # the evaluator response.
            deadline.ensure_remaining(job_deadline, "evaluate")
            return finish(
                _approved_response(
                    clean_topic,
                    evidence,
                    sanitized_report,
                    eval_feedback,
                    revisions,
                )
            )

        if eval_status == "needs_revision":
            next_reason = "evaluator_needs_revision"
            revision_feedback = _combine_revision_feedback(
                {
                    "evaluator": [
                        f"Evaluator requested revision: {eval_feedback}"
                    ],
                    "evaluator_issues": eval_issues,
                },
                validation_feedback,
            )
            last_feedback = (
                agents.revision_feedback_text(revision_feedback)
                or "Evaluator requested a revision."
            )
            continue

        next_reason = "evaluator_failed"
        revision_feedback = _combine_revision_feedback(
            {
                "evaluator": [
                    f"Evaluator returned status 'failed': {eval_feedback}"
                ],
                "evaluator_issues": eval_issues,
            },
            validation_feedback,
        )
        last_feedback = (
            agents.revision_feedback_text(revision_feedback)
            or "Evaluator returned a failed status."
        )

    final_feedback = last_feedback or "No approved evaluation was obtained."
    return finish(
        _failed_response(
            clean_topic,
            evidence,
            last_report,
            final_feedback,
            MAX_REVISIONS,
        )
    )
