"""Focused tests for metrics.py safety guarantees.

The metrics module is the only place that decides what may be recorded.
These tests pin the allowlist, the text bounds, and the rule that
instrumentation failures never interrupt the request being measured.
No network access and no files are created.
"""
from __future__ import annotations

import json
import logging

import metrics


def _records(caplog):
    return [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == metrics.LOGGER_NAME
    ]


def test_record_keeps_only_allowlisted_fields(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    metrics.record(
        "openrouter",
        action="summarize",
        status="invalid_response",
        reason="content_not_json",
        model="meta-llama/llama-3.3:free",
        finish_reason="length",
        http_status=200,
        duration_ms=12,
        # Everything below must be dropped by the allowlist:
        topic="rodent traps",
        prompt="system prompt text",
        api_key="sk-or-secret-value",
        evidence="Rats avoided the trap",
        report={"title": "Rodent trap results"},
        authorization="Bearer sk-or-secret-value",
        finish="stop",
    )

    (record,) = _records(caplog)
    assert record["stage"] == "openrouter"
    assert record["status"] == "invalid_response"
    assert record["reason"] == "content_not_json"
    assert record["model"] == "meta-llama/llama-3.3:free"
    assert record["finish_reason"] == "length"
    assert record["http_status"] == 200
    assert record["duration_ms"] == 12
    assert set(record) <= set(metrics._ALLOWED_FIELDS) | {"ts"}

    serialized = json.dumps(record)
    for secret in (
        "rodent traps",
        "system prompt",
        "sk-or-secret-value",
        "Rats avoided",
        "Rodent trap results",
        "Bearer",
    ):
        assert secret not in serialized


def test_record_bounds_and_cleans_text_fields(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    metrics.record(
        "openrouter",
        model="m" * 500,
        finish_reason="s\x00t\x00o\x00p"[:400],
        reason="x" * 500,
    )

    (record,) = _records(caplog)
    assert len(record["model"]) <= metrics.MAX_TEXT_CHARS
    assert len(record["finish_reason"]) <= metrics.MAX_TEXT_CHARS
    assert len(record["reason"]) <= metrics.MAX_TEXT_CHARS
    assert "\x00" not in record["finish_reason"]


def test_record_drops_invalid_values_instead_of_failing(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    metrics.record(
        "openrouter",
        model=object(),  # not a string -> dropped
        finish_reason=["stop"],  # not a string -> dropped
        duration_ms=-5,  # out of bounds -> dropped
        http_status=True,  # bool is not an int here -> dropped
    )

    (record,) = _records(caplog)
    assert record["stage"] == "openrouter"
    assert "model" not in record
    assert "finish_reason" not in record
    assert "duration_ms" not in record
    assert "http_status" not in record


def test_record_never_raises_when_logging_fails(monkeypatch):
    """Instrumentation failures must never interrupt research execution."""

    def boom(*args, **kwargs):
        raise RuntimeError("logger failure")

    monkeypatch.setattr(metrics.LOGGER, "info", boom)

    metrics.record("openrouter", model="m", finish_reason="stop")


def test_record_without_a_valid_stage_emits_nothing(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    metrics.record(123)  # stage must be a string -> nothing emitted
    metrics.record("")  # empty stage cleans to nothing -> nothing emitted

    assert _records(caplog) == []


def test_record_accepts_bounded_deadline_fields(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    metrics.record(
        "pipeline",
        status="failed",
        deadline_exhausted=True,
        deadline_exhaustion_stage="evaluate",
        deadline_budget_ms=240000,
        remaining_budget_ms=0,
    )

    (record,) = _records(caplog)
    assert record["deadline_exhausted"] is True
    assert record["deadline_exhaustion_stage"] == "evaluate"
    assert record["deadline_budget_ms"] == 240000
    assert record["remaining_budget_ms"] == 0
    assert set(record) <= set(metrics._ALLOWED_FIELDS) | {"ts"}


def test_record_drops_malformed_deadline_fields(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    metrics.record(
        "pipeline",
        deadline_exhausted="yes",  # must be a real bool
        deadline_exhausted_stage="evaluate",  # unknown field -> dropped
        deadline_exhaustion_stage=object(),  # not text -> dropped
        deadline_budget_ms=-1,  # negative -> dropped
        remaining_budget_ms=True,  # bool is not an int here -> dropped
    )

    (record,) = _records(caplog)
    assert "deadline_exhausted" not in record
    assert "deadline_exhausted_stage" not in record
    assert "deadline_exhaustion_stage" not in record
    assert "deadline_budget_ms" not in record
    assert "remaining_budget_ms" not in record
