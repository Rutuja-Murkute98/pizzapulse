# CLAUDE.md — PizzaPulse

## Project summary
PizzaPulse is a production-grade Text-to-SQL chatbot for Domino's store managers.
A manager asks a question in plain English (e.g. "How many pizzas were ordered in
Banjara Hills last week?"). A LangGraph agent writes SQL, validates it, runs it
against PostgreSQL (read-only), and Claude explains the result in simple language.

## Stack
- **Database:** PostgreSQL
- **Backend + Web UI:** Flask (serves both the JSON API and the HTML/CSS/JS templates)
- **Agent orchestration:** LangGraph
- **LLM:** Claude API (Anthropic SDK)
- **SQL validation:** sqlglot
- **Packaging / deployment:** Docker + docker-compose
- **Testing:** pytest

**Not allowed:** Streamlit, FastAPI, or any separate frontend framework/server.
The UI is plain Jinja2 templates + static CSS/JS served by Flask.

## Folder layout
| Folder   | Purpose |
|----------|---------|
| `src/`   | Application code (db layer, semantic layer, agent, Flask app, templates, static) |
| `data/`  | Synthetic data generation scripts and generated CSVs |
| `db/`    | SQL schema, migrations, seed scripts, read-only role setup |
| `tests/` | Unit and integration tests (pytest) |
| `evals/` | Question → expected-answer eval sets and the eval runner |
| `docs/`  | Architecture notes, diagrams, decisions |

## Coding rules
- Python 3.11+, type hints on all public functions, docstrings on modules and public functions.
- Format with `black`, lint with `ruff`. Keep functions small and single-purpose.
- All configuration comes from environment variables (see `.env.example`). Never hard-code
  secrets, hostnames, or API keys.
- Use parameterized queries in any hand-written SQL. Never build SQL with f-strings from user input.
- Prompts live in their own files/modules, not inline strings scattered through code.
- Every new module gets at least one test in `tests/`.
- Log with the standard `logging` module (structured where possible); no `print` in app code.
- Keep dependencies minimal and pinned in `requirements.txt`.
- Timezone: business logic uses **Asia/Kolkata (IST)** for dates like "today" / "last week".

## Safety rules (non-negotiable)
1. **Read-only, SELECT-only.** The app connects with a dedicated read-only Postgres role.
   Every LLM-generated query is parsed with sqlglot and rejected unless it is a single
   `SELECT` (CTEs allowed). No INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE/GRANT/COPY,
   no multiple statements, no function calls that write or touch the filesystem.
2. **Enforce limits.** Add a `LIMIT` when missing, cap max rows returned, and set a
   statement timeout on every query.
3. **No customer PII to the LLM.** Customer names, phone numbers, emails, and addresses
   must never be sent to Claude — not in schema samples, not in result rows, not in logs
   sent to third parties. Expose only aggregated or anonymised fields to the agent;
   mask/strip PII columns before results reach the explainer.
4. **Store-level access control.** A manager only sees data for their own store(s). This is
   enforced in the DB layer (row-level security or forced filters), never by trusting the prompt.
5. **No secrets in code or git.** `.env` is git-ignored; only `.env.example` is committed.
6. Treat user questions as untrusted input (prompt-injection resistant prompts, no tool
   that can modify data).

## Workflow
- Follow `plan.md`. Work on **ONE phase at a time**.
- At the end of each phase: summarise what was done, tick the checkboxes in `plan.md`,
  and **ask the user before moving to the next phase**.
- Don't start code for a later phase "while you're at it".
- If a decision affects schema, safety, or architecture, ask first.
