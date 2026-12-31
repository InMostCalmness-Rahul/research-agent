# research-agent

**research-agent** is a local Python AI research application: question → evidence (Tiffin search engine) → report (OpenRouter) → evaluation → web dashboard.

Run everything locally on `127.0.0.1` — no build step, no frontend framework, no external dashboard assets.

## What it does

1. You enter a research question.
2. The Tiffin search engine discovers and inspects web sources.
3. Extracted page slices become evidence items with citations.
4. OpenRouter generates a structured report with evidence citations.
5. The evaluator validates each key point against exact evidence quotations.
6. Reports are revised (up to 2 times) until approved or the budget is exhausted.
7. Results render in a plain HTML/CSS/JavaScript dashboard.

## Tech stack

| Layer | Technology |
|-------|------------|
| Runtime | Python 3.14 |
| Server | FastAPI + Uvicorn |
| HTTP client | `httpx[http2]` |
| Search/extraction | Tiffin engine (`selectolax`, `pdfplumber`, `bm25s`, `flashrank`, `tokenizers`) |
| Model integration | OpenRouter via direct `httpx` (no OpenAI SDK) |
| Dashboard | Plain HTML/CSS/JavaScript |
| Testing | `pytest` |

## Quick start

```powershell
# Clone
git clone https://github.com/InMostCalmness-Rahul/research-agent.git
cd research-agent

# Create and activate virtual environment
py -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install dependencies
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check

# Configure
Copy-Item .env.example .env
# Edit .env: set OPENROUTER_API_KEY (and optionally TAVILY_API_KEY)

# Run
.\.venv\Scripts\python.exe app.py
```

Open `http://127.0.0.1:8787/` in your browser.

## Run tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Current results: **795 passed** (287 engine, 75 evidence-retrieval, 227 agent, 155 pipeline, 30 FastAPI integration, 7 metrics, 14 dashboard). Tests make no external network calls.

## API endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `POST /research` | POST | Run a research question; returns `approved`, `failed`, or `no_evidence` |
| `GET /health` | GET | Health check (`{"status": "ok"}`) |
| `GET /` | GET | Serve the research dashboard |
| `POST /find` | POST | Search and rank pages |
| `POST /inspect` | POST | Get page outline and slice list |
| `POST /open` | POST | Open one slice's content |

See [docs/api.md](docs/api.md) for full request/response contracts.

## Project structure (key files)

- `app.py` — Integrated FastAPI app: `/research`, `/health`, dashboard
- `pipeline.py` — Validation, evaluation, revision orchestration
- `agents.py` — OpenRouter summarization/evaluation
- `research.py` — In-process evidence retrieval from Tiffin engine
- `deadline.py` — Total pipeline deadline primitives
- `metrics.py` — Safe allowlisted per-stage metrics
- `web/index.html` — Plain HTML/CSS/JavaScript dashboard
- `server.py`, `find.py`, `fetch.py`, `extract.py`, `sources.py` — Integrated Tiffin engine (unchanged)
- `tests/` — 795 automated tests

## Security

- Runs locally on `127.0.0.1` only — not hardened for public exposure
- API keys stay server-side; never logged or sent to the browser
- Evidence text is sent to OpenRouter when summarizing/evaluating
- All dynamic dashboard content rendered via `textContent`/DOM nodes, never `innerHTML`

See [docs/security-and-privacy.md](docs/security-and-privacy.md).

## Detailed documentation

| Document | Contents |
|----------|----------|
| [docs/PRD.md](docs/PRD.md) | Product requirements and detailed specification |
| [docs/architecture.md](docs/architecture.md) | Components, request lifecycle, evidence flow |
| [docs/api.md](docs/api.md) | Full API reference with request/response examples |
| [docs/development.md](docs/development.md) | Setup, testing strategy, troubleshooting |
| [docs/security-and-privacy.md](docs/security-and-privacy.md) | Trust boundaries, key handling, privacy limits |
| [docs/analytics-and-dashboard.md](docs/analytics-and-dashboard.md) | Current metrics vs planned SQLite analytics |
| [docs/openrouter-runtime-reliability.md](docs/openrouter-runtime-reliability.md) | OpenRouter retry policies, deadline behaviour, reliability |
| [ROADMAP.md](ROADMAP.md) | Ten-phase plan, implemented vs planned |
| [CHANGELOG.md](CHANGELOG.md) | Change history |
| [AGENTS.md](AGENTS.md) | Authoritative implementation specification |
