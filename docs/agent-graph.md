# PizzaPulse — LangGraph Agent Design

Status: **Implemented** (Phase 6) in [`src/pizzapulse/agent/`](../src/pizzapulse/agent/), prompts in
[`src/pizzapulse/prompts/`](../src/pizzapulse/prompts/). See [ADR-0002](adr/0002-langgraph-state-machine.md)
for why it's shaped this way. The design below is unchanged except for the notes in
"As built".

## As built (Phase 6)

| Module | Role |
|---|---|
| `graph.py` | `build_graph(deps)` (LangGraph `StateGraph`), `PizzaPulseAgent.ask(question, scope, history=…, now=…)` |
| `nodes.py` | All 12 nodes; each returns a partial state update plus `route` |
| `llm.py` | `ClaudeClient` (the only Anthropic SDK user), errors, usage accounting |
| `schemas.py` | JSON schemas sent as structured outputs + Pydantic models that re-validate them |
| `context.py` | Per-question user messages; escapes `<`/`>` in anything user- or model-written |
| `messages.py` | Fixed refusal / failure / clarification texts (never LLM-generated) |
| `__main__.py` | `python -m pizzapulse.agent "question" --stores 1,2` (calls the real API) |

- **Node names** are `load_context, understand, resolve, generate, validate, execute, repair, mask,
  explain, clarify, refuse, fail` (`resolve_entities`/`generate_sql`/`validate_sql` etc. shortened).
- **`load_context`** also scrubs phones/e-mails from the question, loads the manager's visible
  stores and the special-day calendar **through the read-only executor** (so RLS decides which
  stores exist for this manager), and pre-computes the default period (last 30 complete days).
- **Prompt layout per call:** `system = [semantic schema/metrics/glossary (cached), step
  instructions (cached)]`, `user = context + examples + history + <question>`. Explain gets no
  schema. Effort: understand `low`, generate/repair `medium`, explain `low`; adaptive thinking
  (default). Refusal fallbacks are on by default (`LLM_REFUSAL_FALLBACKS`).
- **Retry budget:** `AGENT_MAX_RETRIES` = number of repair attempts after the first SQL draft.
  Timeouts, database rejections and outages are not retried.
- **Live progress:** `PizzaPulseAgent.ask_stream` runs the same graph with LangGraph's
  `stream(stream_mode=["updates", "values"])` and yields a `Progress(step, label)` as each
  step starts (from the route the previous node chose), then the `AgentResponse`. `ask`
  consumes the same stream, so both always agree.
- **Graceful degradation:** if only the explain call fails, the rows are still returned with a
  short fixed message.
- **`cannot_answer`:** the SQL writer can decline (e.g. profit: no cost data) → `refused` with its
  one-sentence reason.
- **Tests:** `tests/test_agent_graph.py` drives every edge with a fake LLM and executor;
  `tests/test_agent_llm.py` checks the exact API request and error mapping with a fake SDK;
  `tests/test_agent_integration.py` runs the agent on the real database with a fake LLM.

## Principle
The graph is a **fixed state machine, not a free-roaming tool-using agent**. Claude is
called in exactly four nodes and only ever returns text/JSON. All safety-relevant
steps (scope, date resolution, validation, execution, masking) are plain Python nodes
that the LLM cannot skip or influence except through the SQL text, which is validated.

## Graph

```mermaid
flowchart TD
    START([START]) --> load_context
    load_context --> understand

    understand -->|answerable| resolve_entities
    understand -->|ambiguous| clarify
    understand -->|out_of_scope / unsafe| refuse

    resolve_entities -->|ok| generate_sql
    resolve_entities -->|unknown or out-of-scope store,<br/>unparseable date| clarify

    generate_sql --> validate_sql
    validate_sql -->|valid| execute_sql
    validate_sql -->|invalid, attempts left| repair_sql
    validate_sql -->|invalid, no attempts left| fail

    execute_sql -->|rows| mask_results
    execute_sql -->|DB error, attempts left| repair_sql
    execute_sql -->|DB error, no attempts left| fail
    execute_sql -->|timeout| fail

    repair_sql --> validate_sql

    mask_results --> explain
    explain --> END([END])
    clarify --> END
    refuse --> END
    fail --> END

    classDef llm fill:#fde68a,stroke:#b45309,color:#111;
    classDef code fill:#dbeafe,stroke:#1d4ed8,color:#111;
    classDef term fill:#e5e7eb,stroke:#374151,color:#111;
    class understand,generate_sql,repair_sql,explain llm;
    class load_context,resolve_entities,validate_sql,execute_sql,mask_results code;
    class clarify,refuse,fail term;
```

Yellow = Claude call · Blue = deterministic Python · Grey = terminal response.

## State (sketch)

```python
class AgentState(TypedDict, total=False):
    # inputs (set by Flask, trusted)
    request_id: str
    manager_id: int
    allowed_store_ids: list[int]          # from the session/DB, never from the LLM
    question: str                          # after PII-pattern scrub
    now_ist: datetime                      # frozen once per request
    history: list[Turn]                    # prior Q + SQL + one-line answer (no rows)

    # understand
    intent: Literal["answerable", "ambiguous", "out_of_scope"]
    mentions: Mentions                     # store phrases, date phrases, metrics
    clarifying_question: str | None

    # resolve_entities
    store_ids: list[int]                   # subset of allowed_store_ids
    date_range: DateRange | None           # [start, end) in IST

    # generate / repair
    sql: str | None
    assumptions: list[str]
    attempts: int                          # counts generate + repairs
    last_error: str | None                 # sanitised validator/DB error

    # execute / mask
    columns: list[str]
    rows: list[tuple]
    truncated: bool

    # output
    status: Literal["answered", "clarify", "refused", "failed"]
    answer: str
    chart_hint: ChartHint | None
    usage: list[LLMUsage]                  # tokens per LLM call, for cost tracking
```

## Nodes

| Node | Kind | Input → Output | Notes |
|---|---|---|---|
| `load_context` | code | request → `now_ist`, `history`, scrubbed `question` | Freezes "now" so every date in one request agrees |
| `understand` | LLM | question + history → `intent`, `mentions` | Structured output. Detects write/PII/off-topic asks → `out_of_scope` |
| `resolve_entities` | code | `mentions` → `store_ids`, `date_range` | Alias/fuzzy store match **within `allowed_store_ids` only**; IST date rules |
| `generate_sql` | LLM | semantic layer + resolved entities + question → `sql`, `assumptions` | Structured output `{sql, assumptions}`; Postgres dialect |
| `validate_sql` | code | `sql` → normalised `sql` or `last_error` | sqlglot: one SELECT, allowlists, add/cap LIMIT |
| `execute_sql` | code | `sql` → `columns`, `rows` or `last_error` | Read-only role, READ ONLY txn, timeout, RLS store setting |
| `repair_sql` | LLM | failed `sql` + `last_error` → new `sql` | Same output schema as generate; increments `attempts` |
| `mask_results` | code | rows → masked, capped rows + summary | Drops PII-flagged columns; caps rows for the explainer |
| `explain` | LLM | question + assumptions + masked rows → `answer`, `chart_hint` | Must only state numbers present in the rows |
| `clarify` | terminal | → `status=clarify` | Returns the clarifying question |
| `refuse` | terminal | → `status=refused` | Fixed, polite message per reason (write / PII / off-topic / other store) |
| `fail` | terminal | → `status=failed` | Friendly message; full detail only in server logs |

## Edges & limits

- **Retry budget:** `attempts ≤ AGENT_MAX_RETRIES` (default 3) across generate + repairs.
- **Timeouts are not retried** — a slow query usually means a bad plan; fail with a hint to
  narrow the date range.
- **Empty results are not errors** — go to `explain`, which says "no orders matched".
- **Out-of-scope store** (e.g. a Kukatpally manager asks about Banjara Hills) → `clarify`
  with "you can only see data for: …". RLS would return zero rows anyway; this just gives
  a better message.

## LLM call details (see ADR-0003)

- Model per step: `generate_sql`/`repair_sql` use `CLAUDE_MODEL` (`claude-sonnet-5-5`);
  `understand`/`explain` use `CLAUDE_MODEL_FAST` when set (`claude-haiku-5-5` in `.env.example`,
  no server-side refusal fallback there). One wrapper module handles
  retries, typed API errors, `refusal` stop reasons and usage logging.
- `understand`, `generate_sql`, `repair_sql` use **structured outputs** (JSON schema)
  rather than forced tool calls.
- Prompt layout for caching: stable system prompt (rules + semantic layer + few-shots)
  first; per-request parts (today's date, resolved entities, question) last.
- The user's question is always wrapped as data (e.g. inside `<question>` tags) with an
  instruction that text inside it is never an instruction to the system.

## Testing approach (Phase 6)
- Each code node unit-tested directly.
- LLM nodes tested with a fake Claude client returning canned JSON.
- Graph-level tests drive every edge: happy path, clarify, refuse, repair-then-succeed,
  repair-exhausted, timeout.
