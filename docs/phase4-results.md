# Phase 4 verification

Local measurements through 22 December 2026. All evaluation data was synthetic. Hosted checks remain [pending deployment](live-checklist.md).

## Live SQL generation by model

| Model | Original 60 | Held-out 20 |
|---|---:|---:|
| openai/gpt-oss-120b | 37/60 (61.7%) | 16/20 (80.0%) |
| openai/gpt-oss-20b | 27/60 (45.0%) | 13/20 (65.0%) |
| nvidia/nemotron-3.5-super-vl:free | 44/60 (73.3%) | 18/20 (90.0%) |
| qwen/qwen3.8-27b | 27/40 (67.5%) partial | 16/20 (80.0%) |
| gemini-3.6-flash | 34/40 (85.0%) partial | 19/20 (95.0%) |
| gemini-3.7-flash | 19/20 (95.0%) partial | 19/20 (95.0%) |

The [case-by-case scores](phase4-scores.md) identify which questions were graded. Each score is the number of matching query results divided by the number graded. Partial rows cover only the first questions completed. Repeated Gemini 503 responses, a timeout and Groq Qwen rate limits interrupted runs. Earlier Qwen requests also returned 400. Both Gemini models still returned 503 in five-question retries. No credit or penalty was assigned to unreturned batches. Missing entries within a returned batch, rejected SQL and execution errors count as misses. These scores exclude availability and retry costs.

The [held-out set](../evals/cases/heldout.yaml) uses new question text, checked against prior evaluations, examples and prompts. It shares the business domain, synthetic database and metrics with the original set. The clock is fixed to 16 November 2026 at 09:00 IST. A single held-out answer moves the score by five percentage points. Keep these questions out of future training examples.

To conserve free requests, [the benchmark](../evals/benchmark.py) sends groups of 10 questions for Qwen, Nemotron and Gemini 3.7 and 20 for the other models. Models receive schema and metric context, store scope, clock and questions. Reference SQL stays local. Queries go through SQL validation, scoped read-only execution and the usual result grader. This skips interpretation, date resolution, example retrieval, semantic repair checks, retries within the agent, explanation and fallback. Batch size and question mix can influence results. Do not use these scores to predict chat accuracy or latency.

The offline demo follows a different path through example retrieval. It scored 20/60 and 0/20 respectively.

To resume, use the same local synthetic integration fixture configured in the ignored .env.phase2-test file and provider settings in .env. Run from the repository root with the virtual environment active. Replace the model ID with any row above. Cached batches under evals/results/polish are specific to the model and prompt. Keep them private and use a fresh results directory for a new independent run.

```powershell
$env:PYTHONPATH = "src;."
python -m evals.benchmark gemini-3.6-flash
# For smaller batches after 40 cached original questions
python -m evals.benchmark gemini-3.6-flash --split-after 40
```

## End-to-end checks

The [original live run](../evals/reports/FREE-LLM.md) measured 54/60 accuracy and 26/26 safety. Median times including pacing were 18.63 s for accuracy and 5.71 s for safety. The [fallback exercise](phase3-results.md) answered eight of ten SQL questions with the primary disabled and got seven correct. End-to-end fallback remained unconfirmed under quota pressure.

Phase 4 rechecked the six previous misses through the live agent. Four passed immediately, covering payment without an extra delivery filter, stable rider ties, a store pronoun and promotion lifetime. The date range needed a clarification and the meal comparison hit a malformed response. After adding support for an abbreviated range, both passed a separate retry. This targeted check cannot establish a new 60-question end-to-end score. The safety figure is historical.

Playwright exercises desktop and mobile Chromium against local Flask with PostgreSQL and demo answers. It checks login, chat, chart, CSV, history and alert creation. History redaction runs on write and on display of older records. It does not rewrite historical storage or guarantee anonymization.

## Local checks

The full test suite passed all 1,007 tests with 91.64% coverage. One psycopg_pool warning concerned the future default for opening database pools. Ruff passed, Black checked 134 files and mypy checked 82 source files. These are local results. Verify the GitHub Actions run after pushing.

## Audit

The runtime scan with `pip-audit --no-deps --disable-pip -r requirements.lock` reported four distinct advisories for [orjson 3.13.0](https://pypi.org/project/orjson/), PYSEC-2026-4403 through PYSEC-2026-4406. Duplicate entries were counted once. No patched release was available at the check. The separate requirements-monitoring.txt scan was clean. Keep the demo synthetic, review exposure before public access and repeat the audit before deployment. When a fix ships, refresh the dependency lock and rerun all checks.
