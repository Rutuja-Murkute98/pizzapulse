# ADR-0001 — One Flask app serves the API and the web UI

**Status:** Accepted (project constraint in `CLAUDE.md`)

## Context
The project rules forbid Streamlit, FastAPI and separate frontend frameworks.

## Decision
A single Flask application (app factory + blueprints) serves:
- JSON API: `/api/chat`, `/health`
- HTML pages: `/login`, `/chat` (Jinja2 templates + plain static JS/CSS using `fetch`)

Run under gunicorn in Docker. Synchronous request handling; the agent runs inside the request.

## Consequences
- One deployable, one process model, sessions shared naturally between UI and API.
- LLM latency (several seconds) ties up a worker → use gunicorn with threads
  (e.g. `--workers 2 --threads 8`) and a request timeout above the agent's worst case.
- If streaming answers are wanted later, Flask can stream via generator responses / SSE
  without changing frameworks.

## Alternatives considered
- FastAPI + SPA — not allowed.
- Background job queue (Celery/RQ) — unnecessary at this scale; adds infra.
