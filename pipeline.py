"""Orchestration pipeline for research-agent.

Runs evidence retrieval through ``research.py``, generates a report with
``agents.summarize()``, validates and sanitizes it programmatically, evaluates
valid reports with ``agents.evaluate()``, and performs at most two revisions
after the initial report.

``run_pipeline()`` returns the exact public ``/research`` response shape:

``{"status": "approved" | "failed" | "no_evidence", "topic": str,
"report": dict | None, "evidence": list[dict], "evaluation": dict | None}``.

Evidence is passed to Groq when summarization or evaluation is called.  The
no-evidence path never calls a model.  All retrieved content remains untrusted
data; programmatic validation in this module is authoritative.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

import agents
import research

MAX_REVISIONS = 2
MAX_ATTEMPTS = MAX_REVISIONS + 1

ResearchCall = Callable[[str], Awaitable[Any]]
SummarizeCall = Callable[[str, list[dict[str, Any]], str | None], Any]
EvaluateCall = Callable[[str, list[dict[str, Any]], dict[str, Any]], Any]

__all__ = ["MAX_REVISIONS", "MAX_ATTEMPTS", "run_pipeline"]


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


def _evidence_lookup(evidence: list[Any]) -> dict[str, dict[str, Any]]:
    """Build an id lookup for evidence items that carry usable id and text."""
    lookup: dict[str, dict[str, Any]] = {}
    for item in evidence:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        text = item.get("text")
        if not _is_non_empty_string(raw_id) or not _is_non_empty_string(text):
            continue
        evidence_id = raw_id.strip()
        if evidence_id not in lookup:
            lookup[evidence_id] = item
    return lookup


def _rejected_point_detail(index: int, point: Any, reasons: list[str]) -> str:
    if isinstance(point, dict) and _is_non_empty_string(point.get("text")):
        text = point["text"].strip()
        excerpt = text if len(text) <= 80 else text[:77] + "..."
        label = f'key point {index} ("{excerpt}")'
    else:
        label = f"key point {index}"
    return f"{label} was rejected: " + " ".join(reasons)


def _validate_and_sanitize_report(
    raw_report: Any,
    evidence_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate a model report in code and return ``(sanitized, feedback)``.

    ``sanitized`` is ``None`` when the report is malformed at the top level or
    has no valid key points.  ``feedback`` is non-``None`` whenever any part of
    the report (including individual key points) was rejected.
    """
    if not isinstance(raw_report, dict):
        return (
            None,
            "Programmatic validation rejected the report: the report must be a "
            "JSON object.",
        )

    top_issues: list[str] = []

    title = raw_report.get("title")
    if not _is_non_empty_string(title):
        top_issues.append("title must be a non-empty string.")

    takeaway = raw_report.get("takeaway")
    if not _is_non_empty_string(takeaway):
        top_issues.append("takeaway must be a non-empty string.")

    limitations = raw_report.get("limitations")
    if not isinstance(limitations, list) or not all(
        isinstance(item, str) for item in limitations
    ):
        top_issues.append("limitations must be a list of strings.")
        clean_limitations: list[str] = []
    else:
        clean_limitations = list(limitations)

    raw_points = raw_report.get("key_points")
    clean_points: list[dict[str, Any]] = []
    rejected_details: list[str] = []
    if not isinstance(raw_points, list) or not raw_points:
        top_issues.append("key_points must be a non-empty list.")
    else:
        for index, point in enumerate(raw_points):
            if not isinstance(point, dict):
                rejected_details.append(
                    _rejected_point_detail(index, point, ["it is not an object."])
                )
                continue

            reasons: list[str] = []

            raw_text = point.get("text")
            if not _is_non_empty_string(raw_text):
                reasons.append("text must be a non-empty string.")

            clean_ids: list[str] = []
            raw_ids = point.get("evidence_ids")
            if not isinstance(raw_ids, list) or not raw_ids:
                reasons.append("evidence_ids must be a non-empty list.")
            else:
                invalid_id_values = False
                for raw_id in raw_ids:
                    if not _is_non_empty_string(raw_id):
                        invalid_id_values = True
                        continue
                    evidence_id = raw_id.strip()
                    if evidence_id not in evidence_by_id:
                        reasons.append(
                            f"it cites unknown evidence ID '{evidence_id}'."
                        )
                    else:
                        clean_ids.append(evidence_id)
                if invalid_id_values:
                    reasons.append(
                        "evidence_ids must contain only non-empty strings."
                    )

            if reasons:
                rejected_details.append(
                    _rejected_point_detail(index, point, reasons)
                )
            else:
                clean_points.append(
                    {"text": raw_text.strip(), "evidence_ids": clean_ids}
                )

    if top_issues:
        feedback_parts = ["Programmatic validation rejected the report: " + " ".join(top_issues)]
        if rejected_details:
            feedback_parts.append(" ".join(rejected_details))
        return None, " ".join(feedback_parts)

    if rejected_details:
        rejection_summary = (
            "Rejected during programmatic validation: "
            + " ".join(rejected_details)
        )
        rejection_feedback = (
            "Programmatic validation rejected one or more key points: "
            + " ".join(rejected_details)
            + " Rejected key points were removed and recorded in limitations. "
            "Retain only key points supported by existing cited evidence IDs."
        )
        if not clean_points:
            return (
                None,
                "Programmatic validation rejected the report because no valid "
                "key points remain: "
                + " ".join(rejected_details),
            )
        clean_limitations.append(rejection_summary)
        sanitized = {
            "title": title.strip(),
            "key_points": clean_points,
            "takeaway": takeaway.strip(),
            "limitations": clean_limitations,
        }
        return sanitized, rejection_feedback

    sanitized = {
        "title": title.strip(),
        "key_points": clean_points,
        "takeaway": takeaway.strip(),
        "limitations": clean_limitations,
    }
    return sanitized, None


def _safe_agent_error_feedback(stage: str, exc: agents.AgentError) -> str:
    """Describe an agent failure without exposing arbitrary exception text."""
    code = getattr(exc, "code", None)
    code_text = code if isinstance(code, str) and code.strip() else "agent_error"
    safe_messages = {
        "configuration_error": "Groq configuration is missing or invalid.",
        "invalid_input": "The request input was rejected.",
        "api_error": "The Groq API request failed.",
        "rate_limit": "The Groq API rate limit was exceeded.",
        "timeout": "The Groq API request timed out.",
        "invalid_response": "The model response was malformed or invalid.",
        "invalid_report": "The model report failed validation.",
    }
    message = safe_messages.get(code_text, f"{stage} failed.")
    if code_text == "invalid_report":
        issues = getattr(exc, "issues", None)
        if isinstance(issues, list):
            safe_issues = [
                item.strip()
                for item in issues
                if isinstance(item, str) and item.strip()
            ]
            if safe_issues:
                message = message.rstrip(".") + ": " + " ".join(safe_issues)
    return f"{stage} error ({code_text}): {message}"


def _error_feedback(stage: str, exc: Exception) -> str:
    if isinstance(exc, agents.AgentError):
        return _safe_agent_error_feedback(stage, exc)
    return (
        f"{stage} failed with an unexpected error "
        f"({type(exc).__name__})."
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


def _combined_feedback(*parts: str | None) -> str:
    cleaned: list[str] = []
    for part in parts:
        if _is_non_empty_string(part):
            text = part.strip()
            if text not in cleaned:
                cleaned.append(text)
    return " ".join(cleaned)


def _evaluator_feedback(prefix: str, feedback: str, issues: list[str]) -> str:
    parts = [f"{prefix}: {feedback}"]
    for issue in issues:
        if issue not in feedback:
            parts.append(issue)
    return " ".join(parts)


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
) -> dict[str, Any]:
    """Run research, summarization, validation, evaluation, and revisions.

    Defaults are resolved at call time so tests can inject fakes or patch the
    underlying modules without network access.  At most ``MAX_REVISIONS`` (2)
    revisions are attempted after the initial report, for at most three
    summarization attempts and three evaluation calls.  Failures never escape
    as exceptions and never produce approval.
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
    revision_feedback: str | None = None

    for attempt in range(MAX_ATTEMPTS):
        revisions = attempt
        validation_feedback: str | None = None

        try:
            raw_report = summarize_call(clean_topic, evidence, revision_feedback)
        except Exception as exc:
            last_report = None
            last_feedback = _error_feedback("Summarizer", exc)
            revision_feedback = last_feedback
            continue

        sanitized_report, validation_feedback = _validate_and_sanitize_report(
            raw_report, evidence_by_id
        )
        last_report = sanitized_report

        if sanitized_report is None:
            last_feedback = (
                validation_feedback
                or "Programmatic validation rejected the report."
            )
            revision_feedback = last_feedback
            continue

        try:
            raw_evaluation = evaluate_call(
                clean_topic, evidence, sanitized_report
            )
        except Exception as exc:
            last_feedback = _combined_feedback(
                _error_feedback("Evaluator", exc), validation_feedback
            )
            revision_feedback = last_feedback
            continue

        try:
            eval_status, eval_feedback, eval_issues = _parse_evaluator_response(
                raw_evaluation
            )
        except _MalformedEvaluation as exc:
            last_feedback = _combined_feedback(
                "Evaluator returned a malformed or invalid response: "
                + " ".join(exc.issues),
                validation_feedback,
            )
            revision_feedback = last_feedback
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
            primary = _evaluator_feedback(
                "Evaluator requested revision", eval_feedback, eval_issues
            )
            last_feedback = _combined_feedback(primary, validation_feedback)
            revision_feedback = last_feedback
            continue

        primary = _evaluator_feedback(
            "Evaluator returned status 'failed'", eval_feedback, eval_issues
        )
        last_feedback = _combined_feedback(primary, validation_feedback)
        revision_feedback = last_feedback

    final_feedback = last_feedback or "No approved evaluation was obtained."
    return _failed_response(
        clean_topic,
        evidence,
        last_report,
        final_feedback,
        MAX_REVISIONS,
    )
