# ADR-0002 — Agent is a fixed LangGraph state machine

**Status:** Accepted (2026-11-15)

## Context
Text-to-SQL needs a few LLM steps (understand, write SQL, fix SQL, explain) interleaved with
strict, deterministic safety steps. A free-form "agent with tools" would let the model
decide whether to validate or which tools to call.

## Decision
Use LangGraph as an explicit graph with conditional edges (see `docs/agent-graph.md`):
`load_context → understand → resolve_entities → generate_sql → validate_sql → execute_sql →
mask_results → explain`, plus a `repair_sql` loop and `clarify` / `refuse` / `fail` exits.

- Claude never receives tools. It only returns text/JSON.
- Validation, execution, scoping and masking are ordinary Python nodes on every path.
- A bounded retry counter (`AGENT_MAX_RETRIES`) caps repair loops.
- No LangGraph checkpointer in v1 (each request is one graph run); conversation history,
  if enabled, is passed in as state.

## Consequences
- Safety does not depend on model behaviour; every edge is unit-testable with a fake LLM.
- Less flexible than an open agent (e.g. it can't "explore" the schema). That's acceptable,
  since the semantic layer gives it everything it needs.
- 3 LLM calls on the happy path (understand, generate, explain) → latency/cost; we can merge
  `understand` into `generate_sql` later if evals show it isn't pulling its weight.

## Alternatives considered
- Single prompt → SQL → run: no clarify path, no repair loop, weak on ambiguity.
- ReAct agent with an `execute_sql` tool: the model controls the loop; harder to bound and test.
