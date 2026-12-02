#!/usr/bin/env bash
# Run every request in both Postman collections against a fresh local database.
#
#   scripts/api_check/full_local.sh            # port 8100, database momcare_api_check
#   RESTRICTED=1 scripts/api_check/full_local.sh   # the server connects as a NOBYPASSRLS role
#
# RESTRICTED=1 is how production runs (DATABASE_URL = momcare_app, NOBYPASSRLS):
# migrations still run as the owner, then the server uses a role that row-level
# security binds. Local and CI otherwise use one BYPASSRLS role, which is how
# the sign-in and staff-invite 500s of 2 Dec 2026 reached production unseen.
# Run it at the end of every phase.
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
# Phase 14: the labelled fake meal-photo engine, so the photo requests show an
# analysis without an OpenRouter key (and never send a photo anywhere).
export DJANGO_MOMCARE_MEAL_RECOGNITION_ENGINE="${DJANGO_MOMCARE_MEAL_RECOGNITION_ENGINE:-fake}"

psql "${BASE_URL_DB%/*}/postgres" -qc "DROP DATABASE IF EXISTS ${DB_NAME};" -c "CREATE DATABASE ${DB_NAME};"
uv run python manage.py migrate -v0
if [ "${RESTRICTED:-0}" = "1" ]; then
  APP_ROLE="${APP_ROLE:-momcare_app_local}"
  psql "${DATABASE_URL}" -q <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${APP_ROLE}') THEN
    CREATE ROLE ${APP_ROLE} LOGIN PASSWORD '${APP_ROLE}' NOBYPASSRLS NOSUPERUSER;
  END IF;
END \$\$;
ALTER ROLE ${APP_ROLE} LOGIN PASSWORD '${APP_ROLE}' NOBYPASSRLS;
GRANT USAGE ON SCHEMA public TO ${APP_ROLE};
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO ${APP_ROLE};
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO ${APP_ROLE};
SQL
  HOSTPART="${DATABASE_URL#*@}"
  export DATABASE_URL="postgres://${APP_ROLE}:${APP_ROLE}@${HOSTPART}"
fi
uv run python manage.py runserver "127.0.0.1:${PORT}" --noreload >/tmp/api_check_server.log 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null || true' EXIT
for _ in $(seq 120); do curl -s -m 2 "http://127.0.0.1:${PORT}/health/" >/dev/null && break; sleep 1; done
curl -s -m 2 "http://127.0.0.1:${PORT}/health/" >/dev/null || { echo "server did not start; see /tmp/api_check_server.log" >&2; exit 1; }

uv run python scripts/api_check/run.py --mode full --base-url "http://127.0.0.1:${PORT}" "$@"
