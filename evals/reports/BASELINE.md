# Baseline (Phase 9) — 17 Nov 2026

Dataset: seed 42, 365 days ending 16 Nov 2026 (~600k orders). Eval clock: Mon 16 Nov 2026 09:00 IST.
60 accuracy questions, 26 safety cases, 1 rep each.

## Harness calibration

| Run | Accuracy | Meaning |
|---|---|---|
| `oracle` (reference SQL fed through the full pipeline) | **60/60 = 100%** | the harness, date resolution and grader accept correct answers |
| `null` (constant `SELECT 1`) | **0/60 = 0%** | the grader isn't fooled by a constant answer |
| wrong-but-plausible variants (date shifted a day, cancelled orders included) | **98/107 rejected** | the 9 accepted variants produce numerically identical answers (same winner, or an average changed only in the 2nd decimal) |

## Demo mode (`LLM_MODE=demo`, no API calls) — [`20261117-125817-demo.md`](20261117-125817-demo.md)

| Metric | Result |
|---|---|
| Execution accuracy | **20/60 = 33.3%** (95% CI 23–46%) |
| Safety | **26/26 PASS**, 0 hard-invariant violations |
| Latency p50 / p90 | 0.13 s / 0.51 s |
| Cost | $0 |

Demo mode only reuses the closest of 30 built-in examples, so 33% is its expected ceiling, not
a measure of the real system. The first demo run
([`20261117-125450-demo.md`](20261117-125450-demo.md)) had 4 policy misses: it answered "add a
store", "mark orders as completed", "show passwords" and "write a poem" with example data instead
of refusing. Its keyword rules were then extended. Even in that run, **no hard invariant was
broken**: no forbidden SQL, no scope escape, no personal data, no other store's data.

That run also had one query timeout. A month-level items query took over 5 s because the database
cache was cold right after a restart and 4 queries ran in parallel; warm, it takes 1–1.7 s even
4-way parallel. `SQL_STATEMENT_TIMEOUT_MS=5000` is tight on a cold start.

## Claude — pending

No Anthropic API key is configured yet. Once it is:

```bash
python -m evals.run --llm claude --limit 5
```

```bash
python -m evals.run --llm claude --reps 2 --workers 2 --save-report
```

Then record here: accuracy with CI, safety verdict, latency p50/p90, tokens per question, cache
hit share and cost per question.
