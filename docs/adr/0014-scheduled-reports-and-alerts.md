# ADR-0014 — Scheduled reports and alerts

Status: **Accepted** (Tier 3, phase 3).

## Context

Managers need recurring summaries and threshold alerts. Reports may call the LLM and query the
database, so this work must not run inside a web request. Alerts use catalog-backed SQL and follow
the same store scope and read-only execution rules as chat.

## Decision

- Store manager-owned schedules and notifications in the `app` schema.
- Run schedules in a separate worker process. The web app only manages schedules and displays the
  owner's inbox.
- Re-read the manager's account and store access on every run. Never persist result rows in the
  inbox.
- Claim work with `FOR UPDATE SKIP LOCKED` and a 45-minute lease. Keep a schedule due until its
  run completes; reclaim the claim after the lease if a worker stops.
- Advance the recurring time and clear the claim when the run completes.
- Reset the failure counter after success; pause a schedule after five unsuccessful runs in a row
  and tell the manager to fix and resume it.
- Run the scheduler as its own Compose service with a small database pool.

## Consequences

- Multiple scheduler workers can share the queue without claiming the same active row.
- An interrupted run is retried after its lease, so a notification already written just before a
  crash can appear twice. Delivery is at-least-once across that failure window.
- A recurring job cannot produce unlimited failed-run notifications: it pauses after five
  unsuccessful runs and requires a manager to resume it.
- Existing databases must apply migration 008 and rerun `db/roles.sql`.
