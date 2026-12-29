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
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any, Awaitable, Callable

import agents
import research

MAX_REVISIONS = 2
MAX_ATTEMPTS = MAX_REVISIONS + 1
SUMMARIZE_TIMEOUT = 60.0
EVALUATE_TIMEOUT = 60.0

ResearchCall = Callable[[str], Awaitable[Any]]
SummarizeCall = Callable[
    [str, list[dict[str, Any]], agents.RevisionFeedback | None], Any
]
EvaluateCall = Callable[[str, list[dict[str, Any]], dict[str, Any]], Any]

__all__ = [
    "MAX_REVISIONS",
    "MAX_ATTEMPTS",
    "SUMMARIZE_TIMEOUT",
    "EVALUATE_TIMEOUT",
    "run_pipeline",
]


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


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


async def _run_stage(
    fn: Callable[..., Any],
    *args: Any,
    timeout: float | None = None,
) -> Any:
    """Run a sync stage off the event loop, or await an async one.

    Timing out or cancelling stops awaiting the coroutine on the event loop;
    it cannot forcibly terminate an already-running synchronous thread.
    """

    async def _invoke() -> Any:
        if inspect.iscoroutinefunction(fn):
            return await fn(*args)
        result = await asyncio.to_thread(fn, *args)
        if inspect.isawaitable(result):
            return await result
        return result

    if timeout is not None:
        return await asyncio.wait_for(_invoke(), timeout=timeout)
    return await _invoke()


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
    calls.  Recoverable failures and timeouts never escape as exceptions and
    never produce approval; ``asyncio.CancelledError`` is allowed to propagate
    and does not forcibly terminate an already-running synchronous thread.
    """
    if not _is_non_empty_string(topic):
        raise ValueError("'topic' must be a non-empty string.")
    clean_topic = topic.strip()

    research_call = research_fn or research.research
    summarize_call = summarize_fn or agents.summarize
    evaluate_call = evaluate_fn or agents.evaluate

    try:
        evidence_result = await research_call(clean_topic)
    except Exception:
        return _no_evidence_response(clean_topic)
    if not isinstance(evidence_result, list) or not evidence_result:
        return _no_evidence_response(clean_topic)

    evidence = list(evidence_result)
    evidence_by_id = _evidence_lookup(evidence)
    if not evidence_by_id:
        return _no_evidence_response(clean_topic)

    last_report: dict[str, Any] | None = None
    last_feedback: str | None = None
    revision_feedback: agents.RevisionFeedback | None = None

    for attempt in range(MAX_ATTEMPTS):
        revisions = attempt
        validation_feedback: agents.RevisionFeedback | None = None

        sanitized_report: dict[str, Any] | None = None
        try:
            raw_report = await _run_stage(
                summarize_call,
                clean_topic,
                evidence,
                revision_feedback,
                timeout=summarize_timeout,
            )
        except asyncio.CancelledError:
            raise
        except agents.AgentValidationError as exc:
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
                continue
        except Exception as exc:
            last_report = None
            revision_feedback = _combine_revision_feedback(
                {"errors": [_error_feedback("Summarizer", exc)]}
            )
            last_feedback = (
                agents.revision_feedback_text(revision_feedback)
                or _error_feedback("Summarizer", exc)
            )
            continue
        else:
            sanitized_report, validation_feedback = _validate_and_sanitize_report(
                raw_report, evidence_by_id
            )

        last_report = sanitized_report

        if sanitized_report is None:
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

        try:
            raw_evaluation = await _run_stage(
                evaluate_call,
                clean_topic,
                evidence,
                sanitized_report,
                timeout=evaluate_timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            revision_feedback = _combine_revision_feedback(
                {"errors": [_error_feedback("Evaluator", exc)]},
                validation_feedback,
            )
            last_feedback = (
                agents.revision_feedback_text(revision_feedback)
                or _error_feedback("Evaluator", exc)
            )
            continue

        try:
            eval_status, eval_feedback, eval_issues = _parse_evaluator_response(
                raw_evaluation
            )
        except _MalformedEvaluation as exc:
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
            return _approved_response(
                clean_topic,
                evidence,
                sanitized_report,
                eval_feedback,
                revisions,
            )

        if eval_status == "needs_revision":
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
    return _failed_response(
        clean_topic,
        evidence,
        last_report,
        final_feedback,
        MAX_REVISIONS,
    )
