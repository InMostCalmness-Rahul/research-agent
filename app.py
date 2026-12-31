"""Research-agent FastAPI application and HTTP integration.

Reuses the existing Tiffin FastAPI application from ``server.py`` so the
``/find``, ``/inspect``, and ``/open`` endpoints and their behavior remain
unchanged.  This module adds ``POST /research``, ``GET /health``, and static
dashboard serving from ``web/index.html``.  The Tiffin lifespan is entered
through a wrapper that guarantees cleanup even when startup/shutdown or the
application context encounters an error.

Calling ``POST /research`` sends evidence text to OpenRouter through
``pipeline.py`` / ``agents.py``.  Never expose API keys, environment values,
or arbitrary exception details through HTTP responses.
"""
from __future__ import annotations

import argparse
import inspect
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse

import metrics
import pipeline
import server

BASE_DIR = Path(__file__).resolve().parent
WEB_INDEX = BASE_DIR / "web" / "index.html"

INVALID_REQUEST_BODY = {
    "error": {
        "code": "invalid_request",
        "message": "'topic' must be a non-empty string.",
    }
}


async def _close_fetcher_safely(application: Any) -> None:
    """Best-effort cleanup when startup fails before the lifespan is entered."""
    fetcher = getattr(application.state, "fetcher", None)
    close = getattr(fetcher, "close", None)
    if callable(close):
        try:
            result = close()
            if inspect.isawaitable(result):
                await result
        except Exception:
            pass


@asynccontextmanager
async def lifespan(application: Any):
    """Wrap the existing Tiffin lifespan with reliable cleanup.

    Entering this context enters ``server.life`` so ``app.state.fetcher`` is
    initialized exactly once.  Cleanup is invoked even when the body raises or
    when shutdown itself errors; cleanup errors during teardown are suppressed
    so they do not mask the original application error.
    """
    manager = server.life(application)
    entered = False
    try:
        await manager.__aenter__()
        entered = True
        yield
    finally:
        if entered:
            try:
                await manager.__aexit__(None, None, None)
            except Exception:
                pass
        else:
            await _close_fetcher_safely(application)


# Reuse the existing FastAPI app (and its /find, /inspect, /open routes).
app = server.app
app.router.lifespan_context = lifespan


@app.get("/health")
async def health() -> dict[str, str]:
    """Report only that the local application process is running."""
    return {"status": "ok"}


DASHBOARD_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; "
        "style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; "
        "connect-src 'self'; "
        "img-src 'none'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}


@app.get("/", include_in_schema=False)
async def dashboard():
    """Serve the static dashboard page from a project-relative path."""
    if not WEB_INDEX.is_file():
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "not_found",
                    "message": "Dashboard not found.",
                }
            },
        )
    return FileResponse(
        WEB_INDEX,
        media_type="text/html",
        headers=DASHBOARD_SECURITY_HEADERS,
    )


async def _read_json_object(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except Exception:
        return None
    if not isinstance(body, dict):
        return None
    return body


@app.post("/research")
async def research_route(request: Request):
    """Validate the topic and delegate unchanged to ``pipeline.run_pipeline``."""
    body = await _read_json_object(request)
    topic = body.get("topic") if body is not None else None
    if not isinstance(topic, str) or not topic.strip():
        return JSONResponse(status_code=400, content=INVALID_REQUEST_BODY)

    clean_topic = topic.strip()
    try:
        result = pipeline.run_pipeline(clean_topic)
        if inspect.isawaitable(result):
            result = await result
        return JSONResponse(content=result)
    except Exception:
        # Never expose exception text, environment values, or API keys.
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "internal",
                    "message": "Internal server error.",
                }
            },
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args(argv)
    # Emit stage-duration metrics to stderr and logs/metrics.jsonl (one JSON
    # line per stage; never keys, prompts, or evidence text).
    metrics.install(str(BASE_DIR / "logs" / "metrics.jsonl"))
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
