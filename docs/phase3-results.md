# Phase 3 verification record

## Release status

Local tests passed on Windows with Python 3.13 and native PostgreSQL 16. Public deployment remains pending. Use the [setup guide](free-deployment.md) for the remaining account and publication steps.

| Check | Observed result |
|---|---|
| Integration | Updated local main to remote 43d608e. Merged Phase 1 at 1965a4a and Phase 2 at 42b1c27, without conflicts. |
| Local main | 975 passed, 89.52% coverage. |
| feat/deploy | 987 passed, 89.63% coverage. Ruff passed, Black checked 130 files and mypy checked 80. |
| GitHub Actions | [Remote main at 43d608e](https://github.com/Rutuja-Murkute98/pizzapulse/actions/runs/50002021791) succeeded. The new native CI jobs require a push and a green run on the new SHA. |
| Fresh DB | Schema, migrations 001–010, managed-role script and verify_security.sql passed on local Postgres. The Neon permission model remains untested. |
| Recovery | A 4,855,599-byte custom pg_dump archive restored into a new scratch DB. All 28 table row counts matched including 90,577 synthetic orders. Observed 14 policies and vector 1.0.0. |
| Restart | Two separate local WSGI app starts returned 200 on /health. Two scheduler --once processes picked up one overdue report, advanced its next run and left exactly one notification with zero failures. Tested with the demo backend on the restored DB. Linux Gunicorn startup is a hosted check. |
| Load | Five local Locust users for 20 seconds, 178 reads each of /live, /health and /api/v1/openapi.json plus one authenticated demo /api/v1/ask. All 535 requests succeeded, overall median 25 ms, p95 86 ms. The question took 331 ms. These times exclude live provider latency. |
| Monitoring | Optional Sentry SDK 3.1.0 captured one sanitized exception with an in-memory test transport. No real DSN or dashboard delivery was tested. |

## Live backup behaviour

Groq was blocked by local model caps before transport. No key was changed. The drill used ten distinct synthetic questions and the SQL pilot harness, including database execution and comparison. Store and date interpretation and the explanation were fixtures. This was a diagnostic across multiple configurations. It does not establish a fresh production accuracy baseline.

| Cases | Observations |
|---|---|
| First two sales questions | Gemini 3.7 Flash answered both correctly after earlier failed route attempts. |
| Daily order trend | No answer after rate limits and timeout. |
| Orders by channel | OpenRouter Nemotron 3.5 Super answered correctly. |
| Cancellation rate | Malformed structured output followed by a timeout and quota rejection. No answer. |
| Top pizzas, delivery time, unique customers and discount | All four answered correctly through OpenRouter Super. |
| Top riders | OpenRouter Super answered but failed reference grading. |

**8/10 answered, 7/10 correct**. The last seven cases used Super then Gemini 3.6 and 3.7. There were six OpenRouter answers and two Gemini answers. A separate live end-to-end check reached the OpenRouter cap after interpretation and got Gemini 429 for SQL. A final attempt with Gemini 3.6 took about 88 seconds for interpretation and timed out at 90 seconds for SQL. No successful fully live end-to-end recovery was demonstrated. Stop testing until quotas refresh. Retry with `python -m evals.fallback --end-to-end --limit 1` after restoring capacity.

- NVIDIA's 400 explicitly identified a degraded upstream function. That response now starts a model cooldown. The previous Ultra route remains selectable. Super is the default router model.
- Gemini 503 explicitly reported high demand. HTTP 429 is a quota or rate limit. Gemini 2.5 Flash was listed but returned 404 for this account. Other Flash versions timed out. Gemini 3.7 is the new default based on two SQL successes, with limited evidence. No privacy setting change was indicated.
- Model selection still honors explicit environment values. No invalid SQL or malformed payload was accepted to improve the score. The earlier 86-case Phase 2 scores belong to the earlier model configuration.
- The local ledger recorded 342/350 rolling attempts, including 40/40 OpenRouter attempts. Shared hosted quotas require migration 010, role grants and LLM_POSTGRES_BUDGET=true. The hosted ledger cannot observe calls made from another database or the local evaluation ledger.

## Security and release limits

pip-audit found four published advisories for [orjson 3.13.0](https://pypi.org/project/orjson/3.13.0/), a transitive runtime dependency. The pinned version was the latest on PyPI at the check. No fixed versions were reported. The optional Sentry pin had no known advisory in the separate scan.

- [PYSEC-2026-4403](https://osv.dev/vulnerability/PYSEC-2026-4403)
- [PYSEC-2026-4404](https://osv.dev/vulnerability/PYSEC-2026-4404)
- [PYSEC-2026-4405](https://osv.dev/vulnerability/PYSEC-2026-4405)
- [PYSEC-2026-4406](https://osv.dev/vulnerability/PYSEC-2026-4406)

Treat these as open risks. Keep access restricted to approved demo accounts, retain request and result limits, and use synthetic data only. Review the advisories before exposing the app to untrusted traffic. When a patched version is available regenerate the hashed lockfile, rerun the audit and repeat regression tests. No advisory was suppressed. The scan covered pinned runtime packages and the optional SDK, not the host operating system.

Remaining checks require the remote accounts. Verify the branch workflow, the free plan usage dashboards, managed DB permissions, TLS, secure cookies, Gunicorn logs, a cold start, scheduler delivery, persistence of quotas across redeploys, a restore drill on the managed platform and optional Sentry ingestion. No public deployment or DNS changes were made.
