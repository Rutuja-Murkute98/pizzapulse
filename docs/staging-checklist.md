# Staging verification checklist

For Phase 3 use the [native free deployment guide](free-deployment.md) and [verification record](phase3-results.md). Hosted checks remain pending.

**Status: UNVERIFIED.** No dedicated staging deployment or documented staging checklist was found
in this repository. The local `pizzapulse_phase1_*` databases are not evidence of an isolated,
running staging environment.

Before production readiness can be verified, provide a staging environment with:

- A separately named database and non-production credentials, isolated from production.
- The same PostgreSQL extensions and role/RLS model as production, with sanitized or synthetic data.
- Separate app and read-only roles, plus a protected admin-only migration/backup credential.
- App and scheduler processes configured in demo mode or with a non-billing test provider.
- A backup/restore rehearsal on staging, migration 008/009 state verification, and role-grant checks.
- App `/health` verification, one test scheduled report, and confirmation that the scheduler restarts.
- A recorded rollback procedure and an operator who can confirm the test results.

Do not mark this checklist verified until those checks run against that isolated environment.
