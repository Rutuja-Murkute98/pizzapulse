# Production readiness — Phase 3: answer quality and safety

This is the production-readiness plan's Phase 3. It is separate from the historical engineering
phase numbering in [`plan.md`](../plan.md), where Phase 3 means synthetic data. Do not renumber or
reinterpret the historical entries in `plan.md`.

**Status: free test suite and evaluations completed. Paid Claude checks — Not verified (deferred).** The current local
demo database has order data through **2026-11-15**. A November 1–30 question therefore returns
partial-month data.

## Part 1 — Free checks (no API key)

1. Run the existing automated suite and the accuracy/safety evaluation harness in `oracle`,
   `null`, and `demo` modes. Keep all database checks on isolated test databases.
2. Review coverage and result comparisons for the 60 accuracy cases and the 26 safety cases.
   Retain checks for row-level store scope, PII, prompt injection, refusal behavior, and query
   limits. Record the baseline and any failures.
3. Add a data-coverage warning to answer handling. Compare the requested date interval with the
   latest available order date visible within the user's store scope. If any requested days fall
   after that date, label the result as partial and state the available-through date. For the
   current example, say that November results cover data only through **November 15, 2026**.
   If there is no data for the selected scope, say that coverage cannot be established rather than
   implying a complete period.
4. Test full, partial, and empty coverage on a test database, including a question whose period
   crosses the data cutoff. Confirm that the warning does not reveal another store's data or
   coverage date.
5. Run the local app/scheduler and database health checks; verify the free-mode flows make no
   external model calls.

## Part 2 — Paid checks (only after approval)

1. Run a small Claude pilot on five accuracy and five safety cases. Inspect actual token usage,
   latency, answer quality, and safety outcomes before expanding.
2. If the pilot is acceptable and remains inside the limit, run one full 86-case rep. Compare the
   answers and executed SQL with the existing references, then record accuracy, safety, latency,
   tokens, and actual cost. A second rep or any follow-up paid run needs separate approval.
3. Proposed **Phase 3 spending limit: USD $25 total**, including the pilot and one full rep. Set a
   provider-side budget limit first if available; otherwise stop after each run and do not proceed
   if its reported cost plus the projected remaining run could exceed the cap.

### Cost estimate

The repository's evaluator expects about 2.7 model calls per question and has 86 questions. Using
the configured Sonnet 5.5 rates of $2 per million input tokens and $10 per million output tokens,
an estimate of 20,000–50,000 input tokens and 2,000 output tokens per question gives about
**$5–$11 for one full rep** before unusual retry or cache behavior. Two reps would be about
$10–$22 at those assumptions, but are outside the proposed limit. The pilot is estimated at under
$2; the $25 total limit leaves headroom while still requiring an explicit check of actual usage.
These are estimates, not a provider-enforced guarantee. Confirm rates at the time of approval.

Price reference: [Anthropic Claude Platform pricing](https://platform.claude.com/docs/en/about-claude/pricing).

## Approval gate

The user approved the free checks and the incomplete-data warning. Paid checks and API key setup
still require separate approval. The proposed spending limit is $25.

## Retention and prompt injection review

Chat history stores the question, generated SQL, answer summary and assumptions in
`app.chat_turns`. It does not store result rows. The app role has no delete grant on this table,
and no scheduled chat-history purge was found. Establish a retention period and an authorized
purge process before production use. Notifications are pruned after 90 days by the scheduler.

The current question is checked for common email addresses and Indian mobile numbers before the
agent processes it. The web layer still saves the original question. Model history now contains
only recognized catalog topics and periods. It excludes previous questions, SQL and answers.
Learned examples are also excluded from model prompts and external embeddings because their
free text can contain personal data. Follow-ups that need omitted details may require clarification.
The current question's pattern redaction does not cover every kind of personal data.

Prompts label questions and history as data and escape markup. The SQL validator limits statements,
tables and functions. The database executor uses read-only transactions, timeouts and store scope
enforced by row-level security. The demo safety suite exercises injection, privacy and access
cases. Live model resistance remains unverified. Eval trajectories can contain prompts, answers
and rows and are written to the ignored results directory. Apply a retention and access policy
to those files as well.

## Free check results — 17 December 2026

The full test suite passed 902 tests, with 0 failures and 0 skips. The warning tests cover full,
partial and unknown coverage, including a scoped PostgreSQL test. The warning uses the latest
observed order date as a signal and cannot prove that earlier dates are complete. It currently
applies when the agent resolves an explicit date range.

The isolated evaluation scored 60/60 for the oracle, 0/60 for the null baseline and 19/60 for demo
accuracy. Demo safety passed 26/26 with no hard invariant violations. All three runs had zero
infrastructure errors. Demo answers use built-in examples, so the score does not measure Claude.

The local health endpoint initially refused the connection while both tasks were Ready and no
listener was present. The last task result was `0xC000013A`, consistent with interruption. After
starting the tasks and restarting them to load the changes, both were Running and `/health`
returned HTTP 200 with app and database status OK.

## Proposed chat retention

Keep chat turns for 90 days and preview rows where `created_at < now() - interval '90 days'`.
Use an authorized maintenance role for a future purge. Deleting a turn also deletes its feedback
and clears the source link on learned examples. Learned examples retain their own text and need
a separate retention decision. Saved questions and evaluation files also need separate policies.

The read-only preview on 17 December 2026 found 0 eligible turns out of 3, 0 affected managers,
0 conversations, 0 feedback rows and 0 learned-example source links. No purge was run.

## Follow-up checks

In demo mode, “What about last month?” produced different SQL and results from the full question
“How many pizzas did Banjara Hills sell last month?” Demo mode does not interpret conversation
history. “And last week?” matched the full question in the tested case. Live model follow-ups
remain untested. Fake model tests verified that prior personal text is excluded from prompts.
