# ADR-0003 — How PizzaPulse calls Claude

**Status:** Accepted (2026-11-15)

## Context
Four graph nodes call Claude. We need predictable JSON, controlled cost and latency, and
safe handling of API errors.

## Decision
- **SDK:** official `anthropic` Python SDK only, behind one wrapper module
  (`src/pizzapulse/agent/llm.py`) so nodes never touch the SDK directly and tests can inject a fake.
- **Model:** from `CLAUDE_MODEL` (default in `.env.example`: `claude-sonnet-5-5`). Swappable
  per environment (e.g. `claude-opus-5-5` if evals show a quality gain worth the cost).
  *Amended:* the light steps (`understand`, `explain`) can run on a cheaper model from
  `CLAUDE_MODEL_FAST` (`.env.example`: `claude-haiku-5-5`); SQL writing and repair stay on
  `CLAUDE_MODEL`. Server-side refusal fallbacks are only requested from models that support
  them (not Haiku). Prompt caches are per model, so each model warms its own cache.
- **Structured output:** `understand`, `generate_sql` and `repair_sql` return JSON via structured
  outputs (`output_config.format` / `messages.parse` with a schema). Forced `tool_choice` is
  not used (current models reject it).
- **Thinking/effort:** adaptive thinking; `effort` tuned per node (lower for understand/explain,
  higher for SQL generation) and fixed after the Phase 9 evals.
- **Prompt caching:** stable prefix first (rules + semantic layer + few-shots, byte-identical
  across requests), volatile parts last (today's date in IST, resolved entities, question).
  Verify with `usage.cache_read_input_tokens`.
- **Prompt files:** one file per node in `src/pizzapulse/prompts/`; no inline prompt strings.
- **Untrusted input:** the question is wrapped in tags and the system prompt states it is data.
- **Errors:** SDK retries for 429/5xx (bounded); typed exception handling; a `refusal`
  stop reason is mapped to `status=refused`. Always check `stop_reason` before reading content.
- **Observability:** log model, tokens (incl. cache reads) and latency per node with `request_id`.
  Never log result rows.

## Consequences
- Easy to swap models and to mock in tests.
- Prompt-cache hit rate depends on keeping the system prompt byte-stable, so no timestamps in it.

## Alternatives considered
- LangChain chat-model wrappers: extra dependency and abstraction; SDK features (structured
  outputs, caching, usage) are simpler to use directly.
