CREATE TABLE IF NOT EXISTS app.llm_attempts (
    ticket bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started timestamptz NOT NULL DEFAULT clock_timestamp(),
    provider text NOT NULL,
    model text NOT NULL,
    tokens integer NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    retry_at timestamptz
);
