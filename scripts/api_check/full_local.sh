#!/usr/bin/env bash
# Run every request in both Postman collections against a fresh local database.
#
#   scripts/api_check/full_local.sh            # port 8100, database momcare_api_check
#
# Drops and recreates the database each time, so the run is repeatable (a second
# run against the same data would only report "already exists"). Needs a local
# Postgres you can create databases on (the DATABASE_URL in .env, with its
# database name swapped) and newman (npm i -g newman).
set -euo pipefail
cd "$(dirname "$0")/../.."

PORT="${PORT:-8100}"
DB_NAME="${DB_NAME:-momcare_api_check}"
BASE_URL_DB="$(grep '^DATABASE_URL=' .env | cut -d= -f2-)"
export DATABASE_URL="${BASE_URL_DB%/*}/${DB_NAME}"

psql "${BASE_URL_DB%/*}/postgres" -qc "DROP DATABASE IF EXISTS ${DB_NAME};" -c "CREATE DATABASE ${DB_NAME};"
uv run python manage.py migrate -v0
uv run python manage.py runserver "127.0.0.1:${PORT}" --noreload >/tmp/api_check_server.log 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true' EXIT
until curl -s -m 2 "http://127.0.0.1:${PORT}/health/" >/dev/null; do sleep 1; done

uv run python scripts/api_check/run.py --mode full --base-url "http://127.0.0.1:${PORT}" "$@"
