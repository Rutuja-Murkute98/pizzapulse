# ADR-0008 — Semantic layer as versioned YAML

> Amended by [ADR-0010](0010-learned-examples-and-embeddings.md): admin-approved examples learned from feedback, ranked with Voyage embeddings in pgvector.

**Status:** Accepted (2026-11-15)

## Context
Text-to-SQL accuracy depends mostly on good schema descriptions, metric definitions and
examples, not on raw DDL.

## Decision
Keep the semantic layer as YAML files in the repo (`src/pizzapulse/semantic/definitions/`, loaded by `semantic/catalog.py`):
- `tables.yaml`: business description of each analytics table/column and join keys.
  *(Phase 4 refinement: the validator's allowlist lives in code, `src/pizzapulse/db/allowlist.py`,
  because it is a security boundary; a test keeps `tables.yaml` and the allowlist in sync.)*
- `metrics.yaml`: canonical SQL for revenue, AOV, pizzas sold, delivery time, cancellations…
- `stores.yaml`: store names, aliases and localities (Banjara Hills, Jubilee Hills, Gachibowli…).
- `examples.yaml`: question → SQL few-shots, each tested against the DB in CI.

Retrieval: the schema is small (~8 tables), so the **full curated schema** goes into the
(cached) system prompt. Few-shots are chosen per question by simple keyword/metric overlap.
No embeddings or vector DB in v1.

## Consequences
- Reviewable diffs; examples double as regression tests.
- If the schema grows a lot, swap the example selector for embeddings without touching the graph.

## Alternatives considered
- Introspecting the live schema: leaks PII column names and has no business meaning.
- A vector store for schema/examples: unnecessary at this size.
