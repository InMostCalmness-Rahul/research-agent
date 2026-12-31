"""Focused tests for the FastAPI integration in app.py.

All pipeline and Tiffin engine stages are mocked.  TestClient runs inside the
application lifespan, but the real fetcher and warm-up task are replaced so no
network access or model call can occur.
"""
from __future__ import annotations

import asyncio
import copy
import types

import pytest
from fastapi.testclient import TestClient

import agents
import app as web_app
import fetch
import pipeline
import server

APPROVED_PAYLOAD = {
    "status": "approved",
    "topic": "rodent traps",
    "report": {
        "title": "Rodent trap results",
        "key_points": [
            {
                "text": "Rats avoided the trap in 8 of 10 trials.",
                "evidence_ids": ["e1"],
            }
        ],
        "takeaway": "The trap was avoided in most recorded trials.",
        "limitations": ["Small sample size."],
    },
    "evidence": [
        {
            "id": "e1",
            "url": "https://example.test/study",
            "title": "Trap study",
            "date": "2024-01-02",
            "trust": 0.9,
            "warnings": [],
            "text": "Rats avoided the trap in 8 of 10 trials.",
        }
    ],
    "evaluation": {
        "status": "approved",
        "feedback": "Every key point is supported.",
        "revisions": 0,
    },
}

NO_EVIDENCE_PAYLOAD = {
    "status": "no_evidence",
    "topic": "nothing found",
    "report": None,
    "evidence": [],
    "evaluation": None,
}

FAILED_PAYLOAD = {
    "status": "failed",
    "topic": "rodent traps",
    "report": None,
    "evidence": [],
    "evaluation": {
        "status": "failed",
        "feedback": "No approved report was obtained.",
        "revisions": 2,
    },
}

INVALID_TOPIC_BODY = {
    "error": {
        "code": "invalid_request",
        "message": "'topic' must be a non-empty string.",
    }
}


@pytest.fixture
def fake_fetchers(monkeypatch):
    """Replace the Tiffin fetcher and warm-up so no background work starts."""
    instances = []

    class FakeFetcher:
        def __init__(self):
            self.closed = 0
            instances.append(self)

        async def close(self):
            self.closed += 1

    async def fake_warm_up():
        return None

    monkeypatch.setattr(server, "Fetcher", FakeFetcher)
    monkeypatch.setattr(server, "warm_up", fake_warm_up)
    return instances


@pytest.fixture(autouse=True)
def no_real_network_or_pipeline(monkeypatch):
    """Fail loudly if a test accidentally calls real services."""

    async def blocked_get(self, *args, **kwargs):
        raise AssertionError("test attempted a real fetch")

    async def blocked_tiffin(body):
        raise AssertionError("test attempted a real Tiffin call")

    async def blocked_pipeline(topic):
        raise AssertionError("test attempted to run the real pipeline")

    def blocked_openrouter(*args, **kwargs):
        raise AssertionError("test attempted to create a real OpenRouter HTTP client")

    monkeypatch.setattr(fetch.Fetcher, "get", blocked_get)
    monkeypatch.setattr(server, "do_find", blocked_tiffin)
    monkeypatch.setattr(server, "do_inspect", blocked_tiffin)
    monkeypatch.setattr(server, "do_open", blocked_tiffin)
    monkeypatch.setattr(agents, "http_client_factory", blocked_openrouter)
    monkeypatch.setattr(pipeline, "run_pipeline", blocked_pipeline)


@pytest.fixture
def client(fake_fetchers):
    with TestClient(web_app.app) as test_client:
        yield test_client


def test_app_reuses_tiffin_app_and_adds_routes_without_duplicates():
    assert web_app.app is server.app

    paths = [getattr(route, "path", None) for route in web_app.app.routes]
    for required in ("/find", "/inspect", "/open", "/research", "/health", "/"):
        assert paths.count(required) == 1


def test_health_reports_only_process_status_and_hides_environment(client, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-openai-key-value")
    monkeypatch.setenv("TAVILY_API_KEY", "secret-tavily-key-value")

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert "secret-openai-key-value" not in response.text
    assert "secret-tavily-key-value" not in response.text
    assert "OPENROUTER_API_KEY" not in response.text
    assert "openai" not in response.text.lower()


@pytest.mark.parametrize(
    "payload",
    [APPROVED_PAYLOAD, NO_EVIDENCE_PAYLOAD, FAILED_PAYLOAD],
    ids=["approved", "no_evidence", "failed"],
)
def test_research_delegates_trimmed_topic_and_returns_pipeline_result_unchanged(
    client, monkeypatch, payload
):
    received = []

    async def fake_pipeline(topic):
        received.append(topic)
        return copy.deepcopy(payload)

    monkeypatch.setattr(web_app.pipeline, "run_pipeline", fake_pipeline)

    response = client.post("/research", json={"topic": "  rodent traps  "})

    assert response.status_code == 200
    assert received == ["rodent traps"]
    assert response.json() == payload
    body = response.json()
    assert set(body) == {"status", "topic", "report", "evidence", "evaluation"}
    assert body["status"] in {"approved", "failed", "no_evidence"}
    if body["status"] == "no_evidence":
        assert body["report"] is None
        assert body["evidence"] == []
        assert body["evaluation"] is None
    elif body["status"] == "approved":
        assert body["report"] is not None
        assert body["evaluation"]["status"] == "approved"
    else:
        assert body["evaluation"]["status"] == "failed"
        assert body["evaluation"]["status"] != "approved"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"topic": ""},
        {"topic": "   "},
        {"topic": "\t\n"},
        {"topic": 123},
        {"topic": None},
        {"topic": ["question"]},
        {"topic": {"text": "question"}},
        {"topic": True},
    ],
)
def test_research_rejects_invalid_topic_with_exact_400_envelope(
    client, monkeypatch, payload
):
    async def must_not_run(topic):
        raise AssertionError("pipeline must not be called for an invalid topic")

    monkeypatch.setattr(web_app.pipeline, "run_pipeline", must_not_run)

    response = client.post("/research", json=payload)

    assert response.status_code == 400
    assert response.json() == INVALID_TOPIC_BODY


@pytest.mark.parametrize(
    "kwargs",
    [
        {"content": b"{not json", "headers": {"content-type": "application/json"}},
        {"content": b"", "headers": {"content-type": "application/json"}},
        {"json": []},
        {"json": ["topic"]},
        {"json": "topic"},
        {"json": None},
    ],
    ids=["malformed-json", "empty-body", "array", "string-array", "string", "null"],
)
def test_research_rejects_malformed_or_non_object_json_with_exact_400_envelope(
    client, monkeypatch, kwargs
):
    async def must_not_run(topic):
        raise AssertionError("pipeline must not be called for malformed JSON")

    monkeypatch.setattr(web_app.pipeline, "run_pipeline", must_not_run)

    response = client.post("/research", **kwargs)

    assert response.status_code == 400
    assert response.json() == INVALID_TOPIC_BODY


def test_research_unexpected_pipeline_exception_is_sanitized(client, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "super-secret-api-key")

    async def exploding_pipeline(topic):
        raise RuntimeError(
            "OPENROUTER_API_KEY=super-secret-api-key unexpected failure in pipeline"
        )

    monkeypatch.setattr(web_app.pipeline, "run_pipeline", exploding_pipeline)

    response = client.post("/research", json={"topic": "rodent traps"})

    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal",
            "message": "Internal server error.",
        }
    }
    assert "super-secret-api-key" not in response.text
    assert "RuntimeError" not in response.text
    assert "unexpected failure" not in response.text


def test_dashboard_serves_configured_html_file(client, monkeypatch, tmp_path):
    expected = (
        b"<!doctype html><html><head><title>Dashboard fixture</title></head>"
        b"<body><h1>Temporary dashboard</h1></body></html>"
    )
    html_file = tmp_path / "index.html"
    html_file.write_bytes(expected)
    monkeypatch.setattr(web_app, "WEB_INDEX", html_file)

    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.content == expected


def test_dashboard_serves_bundled_research_index(client, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-dashboard-key")
    monkeypatch.setenv("TAVILY_API_KEY", "secret-dashboard-tavily-key")

    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "connect-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert response.content == web_app.WEB_INDEX.read_bytes()
    assert b'id="research-form"' in response.content
    assert b'id="dashboard-script"' in response.content
    assert "secret-dashboard-key" not in response.text
    assert "secret-dashboard-tavily-key" not in response.text
    assert "OPENROUTER_API_KEY" not in response.text


def test_dashboard_missing_file_returns_safe_404(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, "WEB_INDEX", tmp_path / "missing.html")

    response = client.get("/")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "not_found",
            "message": "Dashboard not found.",
        }
    }


def test_existing_find_endpoint_still_delegates_and_maps_errors(client, monkeypatch):
    calls = []

    async def fake_find(body):
        calls.append(body)
        return {"results": [{"url": "https://example.test", "title": "Example"}]}

    monkeypatch.setattr(server, "do_find", fake_find)
    monkeypatch.setattr(server, "log", lambda *args: None)

    response = client.post("/find", json={"query": "pumps"})

    assert response.status_code == 200
    assert response.json() == {
        "results": [{"url": "https://example.test", "title": "Example"}]
    }
    assert calls == [{"query": "pumps"}]

    async def failing_find(body):
        raise server.Fail("unsupported", "'query' must be a non-empty string.")

    monkeypatch.setattr(server, "do_find", failing_find)
    error_response = client.post("/find", json={"query": ""})

    assert error_response.status_code == 200
    assert error_response.json() == {
        "error": {
            "code": "unsupported",
            "message": "'query' must be a non-empty string.",
        }
    }


def test_lifespan_enters_tiffin_lifespan_once_and_closes_fetcher_once(fake_fetchers):
    with TestClient(web_app.app) as client:
        assert len(fake_fetchers) == 1
        fetcher = fake_fetchers[0]
        assert server.app.state.fetcher is fetcher
        assert fetcher.closed == 0

        assert client.get("/health").status_code == 200
        assert len(fake_fetchers) == 1
        assert fetcher.closed == 0

    assert fetcher.closed == 1


def test_lifespan_cleans_up_when_body_raises(fake_fetchers):
    fake_app = types.SimpleNamespace(state=types.SimpleNamespace())

    async def run():
        with pytest.raises(RuntimeError, match="body failure"):
            async with web_app.lifespan(fake_app):
                raise RuntimeError("body failure")

    asyncio.run(run())

    assert len(fake_fetchers) == 1
    assert fake_fetchers[0].closed == 1


def test_lifespan_suppresses_shutdown_error_after_attempting_close(
    monkeypatch, fake_fetchers
):
    instances = []

    class BadCloseFetcher:
        def __init__(self):
            self.closed = False
            instances.append(self)

        async def close(self):
            self.closed = True
            raise RuntimeError("shutdown failure with secret details")

    async def fake_warm_up():
        return None

    monkeypatch.setattr(server, "Fetcher", BadCloseFetcher)
    monkeypatch.setattr(server, "warm_up", fake_warm_up)

    with TestClient(web_app.app) as client:
        assert client.get("/health").status_code == 200

    assert len(instances) == 1
    assert instances[0].closed is True


def test_lifespan_startup_error_closes_created_fetcher(fake_fetchers, monkeypatch):
    fake_app = types.SimpleNamespace(state=types.SimpleNamespace())

    # ``warm_up()`` is not awaitable here, so create_task fails after the
    # fetcher has been assigned to state.
    monkeypatch.setattr(server, "warm_up", lambda: 42)

    async def run():
        with pytest.raises(TypeError):
            async with web_app.lifespan(fake_app):
                pass

    asyncio.run(run())

    assert len(fake_fetchers) == 1
    assert fake_fetchers[0].closed == 1


def test_main_binds_only_to_loopback_and_installs_metrics(monkeypatch):
    calls = []
    installs = []

    def fake_run(application, **kwargs):
        calls.append((application, kwargs))

    def fake_install(log_file=None):
        installs.append(log_file)

    monkeypatch.setattr(web_app.uvicorn, "run", fake_run)
    monkeypatch.setattr(web_app.metrics, "install", fake_install)

    web_app.main(["--port", "9012"])

    assert len(calls) == 1
    application, kwargs = calls[0]
    assert application is web_app.app
    assert kwargs["host"] == "127.0.0.1"
    assert kwargs["port"] == 9012
    # Real runs emit stage metrics to the gitignored logs directory.
    assert len(installs) == 1
    assert installs[0].endswith("metrics.jsonl")
    assert "logs" in installs[0].replace("\\", "/").split("/")
