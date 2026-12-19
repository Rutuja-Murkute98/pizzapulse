\set ON_ERROR_STOP on
\set managed true
\getenv app_user DB_APP_USER
\getenv readonly_user DB_READONLY_USER
\getenv app_password DB_APP_PASSWORD
\getenv readonly_password DB_READONLY_PASSWORD
\set statement_timeout_ms 10000
\ir roles.sql
