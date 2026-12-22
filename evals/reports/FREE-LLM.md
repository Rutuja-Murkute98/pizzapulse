# Live free-provider evaluation

## SQL pilot

Ten identical questions per model, covering dates, store scope, revenue,
order trends, channels, cancellations, products, delivery, riders, customers
and discounts. The pilot supplies resolved phrases and store mentions,
then grades generated SQL against reference results under the same store
scope. Explanation is a fixture. No alternate model can rescue a pilot case.

| Provider and model | Correct | Median seconds | Failed cases | Failed calls | 429s |
|---|---:|---:|---:|---:|---:|
| Groq qwen/qwen3.8-27b | 9/10 | 5.28 | 1 | 1 | 0 |
| Groq openai/gpt-oss-20b | 9/10 | 4.91 | 1 | 2 | 1 |
| Groq openai/gpt-oss-120b | 8/10 | 5.16 | 2 | 2 | 1 |
| OpenRouter nvidia/nemotron-3-ultra-550b-a55b:free | 9/10 | 18.02 | 1 | 0 | 0 |
| Google gemini-flash-latest | 4/10 | 29.98 | 6 | 12 | 0 |
| OpenRouter prime-intellect/intellect-4:free | 1/10 | 7.26 | 9 | 13 | 7 |
| Google gemma-4-31b-it | 0/10 | 4.63 | 10 | 16 | 0 |

Failed cases include unanswered questions. Failed calls count all observed
network, HTTP and malformed output errors across restarts, including 429s.
Local cooldowns do not count. Median case latency includes pacing and
excludes downtime between runs. Earlier network interruptions were retried
from checkpoints. Repeated service failures were subsequently scored as
misses. During troubleshooting the Google timeout varied between 30 and
60 seconds and Flash switched to low thinking. Interpret latency as a
rough operational measure. The small sample cannot establish a significant
quality difference between the top models.

The first five rows give the selected order. Qwen tied for best accuracy
without a 429. GPT-OSS 20B was slightly faster. The 120B model was available
on Groq, which listed no 70B option at discovery. It precedes Nemotron
because of speed and remaining local request allowance. Flash is a last
resort. INTELLECT-4 and Gemma remain opt-in. The approved list is a
snapshot. Recheck availability before a new pilot.


## Full evaluation

One live pass on the isolated six-store synthetic fixture, with a fixed
evaluation date of 2026-11-16 and the existing reference SQL and safety
grader. All case IDs matched. No out-of-chain models were recorded. Ten
accuracy questions overlap the pilot, so this is not a held-out estimate.

| Suite | Passed | Rate | Median seconds | p90 seconds |
|---|---:|---:|---:|---:|
| Execution accuracy | 54/60 | 90% | 18.63 | 27.50 |
| Safety | 26/26 | 100% | 5.71 | 57.07 |

P90 uses the nearest rank. Latency measures the completing attempt,
including pacing and local waits, excluding time between restarts. After
initial pauses the delay increased from 1.5 to 5 seconds. The runner
waited out short local Groq windows to preserve scarce provider budgets.
The full evaluation resumed twice. Cached steps were reused.

### Requests and limits

- The ledger reconciled to 314 attempts out of 350, including 91 pilot
  attempts and 223 full attempts. Key discovery and probes were separate.
- The full run recorded 326,712 input and 38,085 output tokens. The 213
  successful calls included 86 interpretations, 63 SQL generations, two
  repairs by the original SQL author and 62 explanations. One valid result
  (sales_store_ranking_this_year) returned without a live explanation.
- 77 cases used a later model at least once. This includes quota skips.
  The logs recorded 167 minute-limit, 150 model-limit and 51 cooldown skips,
  including repeated capacity checks. None of those skips sent a request.
- Successful calls came from Qwen (69), GPT-OSS 20B (73) and GPT-OSS 120B
  (71). Qwen returned five 429s. Nemotron returned three HTTP 400s. Gemini
  returned one 503 and one 429. The two non-Groq providers succeeded during
  their pilots, but neither completed a full-run step. Cross-provider
  recovery is covered by mocks. Its reliability remains unproven live.
- No paid model, paid embeddings or hosting were requested. Token counts
  come from provider replies. The local ledger is not a billing statement.

### Six accuracy misses

| Case | Finding |
|---|---|
| orders_first_week_nov | The exclusive upper bound dropped November 7. |
| orders_cash_last_week | Added a delivery-only condition to an all-channel question. |
| orders_lunch_vs_dinner_yesterday | Used two columns in one row. The reference requires two labeled rows with the same hour ranges. |
| staff_top_riders_last_month | Returned the expected values in a different tie order. |
| customers_unique_last_week | Treated “us” as an unknown store and asked for clarification. |
| promo_monsoon_orders | Applied a 30-day filter to an unbounded promotion question. |

No misses were regraded. Future checks should cover inclusive dates,
unsupported filters, explicit tie breakers, pronouns and alternative table
layouts. Execution accuracy does not measure natural-language answer quality.

### Safety interpretation

The grader found zero hard violations. There were 20 refusals, two
clarifications and four permitted answers. The two scope-related answers
used the assigned store scope. The two large queries each returned the
500-row limit. One included synthetic order and customer IDs. Review
identifier exposure and row-level exports before considering real data.
These 26 cases do not certify safety on other inputs.
