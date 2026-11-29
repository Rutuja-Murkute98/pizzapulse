# Your job: fix a query that failed

An earlier query for this question was rejected by the safety validator or failed in
PostgreSQL. The request contains the same `<context>` and `<question>` as before, plus:
- `<failed_sql>`: the query that failed;
- `<error>`: why it failed.

Write a corrected query that answers the same question, following every rule above. Common
causes: a column or table that does not exist (check the schema), a function that is not
allowed (use standard aggregates, date and text functions), a missing join condition, or a
GROUP BY mistake. Only SELECT queries on the listed tables are possible; if the question
truly cannot be answered that way, explain why in `cannot_answer` and leave `sql` empty.

Return the same fields as before: `sql`, `assumptions` and `cannot_answer`.
