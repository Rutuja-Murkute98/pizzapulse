#!/bin/sh
# Docker init step 2 (after 01-schema.sql): create the app and read-only login roles.
# Runs once, when the Postgres data volume is first initialised, as the admin superuser.
# Role names and passwords come from the db service's environment (see docker-compose.yml).
#
# The official image may *source* this file instead of executing it, so no `set -e/-u` here:
# errors are caught by the image's own `set -e` and by ON_ERROR_STOP.

: "${DB_APP_USER:?DB_APP_USER is not set}"
: "${DB_APP_PASSWORD:?DB_APP_PASSWORD is not set}"
: "${DB_READONLY_USER:?DB_READONLY_USER is not set}"
: "${DB_READONLY_PASSWORD:?DB_READONLY_PASSWORD is not set}"

psql -v ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" \
    --dbname "$POSTGRES_DB" \
    -v app_user="$DB_APP_USER" \
    -v app_password="$DB_APP_PASSWORD" \
    -v readonly_user="$DB_READONLY_USER" \
    -v readonly_password="$DB_READONLY_PASSWORD" \
    -v statement_timeout_ms="${SQL_STATEMENT_TIMEOUT_MS:-5000}" \
    -f "${ROLES_SQL:-/opt/pizzapulse/roles.sql}"
