# ADR-0010: Learned examples from feedback, ranked with Voyage embeddings

Status: **Accepted** (Tier 2, phase 1). Amends [ADR-0008](0008-semantic-layer-yaml.md), which
chose "no vector DB at first".

## Context
The SQL writer gets 4 few-shot examples chosen by keyword score from 30 hand-written examples.
Managers ask many questions those 30 don't cover well, and there was no way to learn from use:
no signal on which answers were right, and no path from a wrong answer to an eval case.

## Decision
- **Feedback.** Every answered question gets 👍 / 👎 (with an optional note) in the chat.
  Stored in `app.answer_feedback`, one row per answer, only by the manager who asked.
- **Learned examples.** A 👍 proposes the answer's *standalone* question (follow-ups resolved),
  its validated SQL and its date assumptions as a **pending** example in `app.learned_examples`.
  Nothing reaches a prompt until an **admin approves** it on `/admin/examples`; approval re-runs
  the sqlglot validator. Admins can reject, retire or re-approve later. The app role can change
  an example's status but not its SQL (column-level grants).
- **Untrusted text.** Learned examples come from users, so their question, context and SQL are
  HTML-escaped inside the prompt (like history), and phone numbers / e-mails are redacted
  before they are stored.
- **Retrieval.** Candidates = catalog examples + approved learned examples (cached 60 s per
  process). Two rankings are merged with reciprocal rank fusion (k = 60): the existing keyword
  score, and cosine distance between **Voyage AI** embeddings (`voyage-4`, 1024 dimensions)
  computed in Postgres with **pgvector**. Example embeddings are cached in
  `app.example_embeddings` by text hash + model, so each example is embedded once.
- **Optional and fail-safe.** Embeddings run only with `EMBEDDINGS_PROVIDER=voyage` and
  `VOYAGE_API_KEY`. Any failure (no key, Voyage down, timeout, DB error) is logged and the
  keyword ranking is used alone; a question is never blocked by retrieval.
- **Eval loop.** `python -m evals.feedback_export` writes 👎 answers as candidate cases for a
  human to turn into reference-SQL eval cases.

## Consequences
- PostgreSQL needs the pgvector extension (Docker image `pgvector/pgvector:pg16`); it is
  installed in the `app` schema, which the read-only role can't use.
- A third party (Voyage) now receives the manager's question (after phone/e-mail scrubbing)
  and example questions. Never result rows, SQL results or `pii` data.
- A malicious or careless manager could try to plant a misleading example; the admin review,
  validator re-check and prompt escaping are the controls. Approved examples are shared across
  all stores, so admins should approve only general, correct questions.
- One extra network call (~100–300 ms) per question when embeddings are on.

## Alternatives considered
- **Postgres full-text search** instead of embeddings: no new provider, but weaker on
  paraphrases. Rejected in favour of semantic matching (user decision), keeping keyword
  scoring as the fallback and as half of the fused ranking.
- **Local embedding model:** no API key, but ~1 GB of PyTorch in the image.
- **Auto-approve liked answers:** faster learning, but lets any manager change every store's
  prompts. Rejected.
