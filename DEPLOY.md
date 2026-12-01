# Deploying the MomCare backend

Written for Railway, but nothing here is Railway-specific beyond the dashboard
names — the same commands work on Render, Heroku or a plain VM.

---

## What runs, and when

The `Procfile` declares two processes.

**`release`** — runs once per deploy, before the new version serves traffic:

```
python manage.py migrate --noinput
python manage.py createcachetable
```

`createcachetable` matters more than it looks. Production caches to the
database, and the cache holds DRF's throttle counters — so without that table
every rate-limited endpoint errors. It is idempotent, so running it on every
deploy is fine.

**`web`** — the server itself:

```
python manage.py collectstatic --noinput
gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --timeout 60
```

`collectstatic` runs here, not in `release`, on purpose. Static files use
`whitenoise.storage.CompressedManifestStaticFilesStorage`, which needs a
manifest file on local disk at request time — and on Railway (like Heroku)
the `release` step and the `web` process do not share a filesystem. Anything
`release` writes to disk is gone by the time `web` starts; only its database
changes (migrations, the cache table) persist. Putting `collectstatic` in
`web`'s own start line guarantees the manifest exists in the exact container
that serves it. Running it before `gunicorn` starts on every boot costs a few
seconds and is idempotent, so this is cheap insurance, not a workaround.

Two workers is deliberate. The free and hobby tiers give roughly 0.5–1 GB, and
each Django worker holds its own copy of the application; more workers on a
small instance means memory pressure, not throughput. Access and error logs go
to stdout so the platform captures them.

---

## What is actually deployed (verified 1 Dec 2026)

Checked in the Railway dashboard, project `momcare`, environment `production`.
Everything else in this file is how to build it; this table is what is there.

| Service | Start command | Schedule | Notes |
|---|---|---|---|
| `web` | `Procfile` (`release` + `web`) | always on | Deploys `main`. The live demo API. |
| `Postgres` | — | always on | With a volume. The only database. |
| `ai-sweeps` | `python manage.py run_ai_sweeps` | `*/15 * * * *` | Care-plan sweep + AI summary refresh. |
| `escalate-alerts` | `python manage.py escalate_alerts` | `*/5 * * * *` | **Created 1 Dec 2026.** Before that, escalation never ran in production. |

Facts that other sections of this file used to get wrong:

- **Railway's shortest cron interval is 5 minutes**, so `escalate_alerts` runs every 5 minutes, not
  every minute. The command computes the tier from the clock, so a late run lands on the correct rung;
  the cost is that a tier change can be noticed up to 5 minutes late. Roadmap Phase 2 moves it to
  Celery beat (every minute) once a worker exists.
- **Every cron service's variables are references to `web`** (`${{web.X}}` in the Raw Editor), so a
  value is changed in one place. In particular `DATABASE_URL=${{web.DATABASE_URL}}` (the restricted
  role), never `${{Postgres.DATABASE_URL}}`.
- **No Redis, no Celery worker, no object-storage bucket.** Everything runs inline in `web` or in the
  crons: care plans are written inside the request, and uploaded files go to the container disk (and
  do not survive a redeploy). Roadmap Phase 2 adds Redis + worker; Phase 6 adds the bucket.
- **The OpenRouter key variable is `DJANGO_OPENROUTER_API_KEY`** (that is what `config/settings/base.py`
  reads). Earlier versions of this file said `OPENROUTER_API_KEY`, which the code never read. The key
  that was set on 1 Dec was rejected by OpenRouter (HTTP 401) and must be replaced.
- **Database roles are correct:** `DATABASE_URL` connects as `momcare_app` (`NOBYPASSRLS`, no DDL);
  `MIGRATION_DATABASE_URL` connects as `postgres` and is used only by `migrate`/`createcachetable`.
- The stored AI model (`AIProviderConfig.current_model`) was `google/gemini-2.5-flash-lite`. Migration
  `ai/0015` only replaces the retired `google/gemini-2.0-flash-001`, so this stored choice is kept.

---

## Environment variables

Set every one of these before the first deploy. Several have no default and the
process will refuse to start without them.

### Required

| Variable | Value |
|---|---|
| `DJANGO_SETTINGS_MODULE` | `config.settings.production` |
| `DJANGO_SECRET_KEY` | 50+ random characters. **Never reuse the development one.** |
| `DJANGO_ALLOWED_HOSTS` | `api.momcare.solutions` — add the platform's own domain too while testing |
| `DJANGO_ADMIN_URL` | A non-obvious path ending in `/`, e.g. `mc-admin-7f3a/`. Not `admin/`. |
| `DATABASE_URL` | From the production Postgres (Railway-hosted — **moved off Neon**, see "Database roles" below), **as the restricted `momcare_app` role — confirmed live and correctly restricted (2026-09-23) via direct `pg_roles`/`pg_class` queries against production.** |
| `MIGRATION_DATABASE_URL` | From the same Railway-hosted Postgres, as the table-owning role. Used only for `migrate` and `createcachetable` — never by the running app. |
| `DJANGO_NUM_PROXIES` | `1` behind a single load balancer |

**Database moved off Neon, Sep 2026 — RLS confirmed enforced on the new
database.** Production Postgres now runs on Railway itself rather than Neon.
Every section below describing "Neon" is describing how the role/RLS setup
was originally built, on the old host — the mechanism carried over correctly.
**Verified directly against the live Railway database, 2026-09-23:**
`DATABASE_URL` connects as `momcare_app`, confirmed via `pg_roles` to be
non-superuser, unable to create databases or roles, and — the specific check
that matters — `rolbypassrls=f`. Confirmed via `pg_class` that
`organization_organization`, `patients_patient`, and `users_user` all have
both `relrowsecurity` and `relforcerowsecurity` set to true. RLS is genuinely
protecting production traffic on the new database, not just present in the
schema.

### Database roles — why there are two connection strings

RLS policies (`organization/migrations/0006_row_level_security.py`) only do
anything against a role that can't bypass them. Every role on this project's
databases used to be the same table-owning role, which has `BYPASSRLS` and
ignores every policy unconditionally — a Postgres limitation, not a flaw in
the policies. Two roles fix this:

- **`MIGRATION_DATABASE_URL`** — the original owner role (on Neon this was
  `neondb_owner`; **the equivalent role name on the current Railway-hosted
  Postgres has not been confirmed in this doc yet — check the actual role
  name in Railway's own database credentials rather than assume it's still
  called this**). Needs to run DDL (`CREATE TABLE`, `ALTER TABLE`), so it
  stays privileged.
- **`DATABASE_URL`** — the `momcare_app` role: `LOGIN`, `NOSUPERUSER`,
  `NOCREATEDB`, `NOCREATEROLE`, `NOBYPASSRLS`, with `SELECT, INSERT,
  UPDATE, DELETE` on every table, `USAGE, SELECT` on every sequence, and
  `ALTER DEFAULT PRIVILEGES` set so both grants extend automatically to
  whatever a future migration adds — no `DROP`/`ALTER`/`TRUNCATE`. This is
  what `web` (gunicorn) actually connects as, so RLS is finally enforced
  for real traffic.

  **This entire section describes the Neon setup and has not been re-verified
  since the database moved to Railway.** Do not assume the restricted
  `momcare_app` role, its grants, or the enforcement it provides survived the
  migration untouched — confirm directly against the new database (the same
  way the original rollout confirmed it: `pg_roles`,
  `information_schema.role_table_grants`, `information_schema.usage_
  privileges`, `pg_default_acl` — see the verification steps a few paragraphs
  below) before trusting that RLS is still enforced in production.

**The switch is handled in `config/settings/production.py`, not the
`Procfile`.** `migrate` and `createcachetable` are detected by command name
(`sys.argv[1]`) and pointed at `MIGRATION_DATABASE_URL` when it's set;
every other invocation — `runserver`, and gunicorn loading `wsgi.py`, which
never goes through `manage.py` at all — uses `DATABASE_URL` as normal. A
Procfile-level env override (`DATABASE_URL=$MIGRATION_DATABASE_URL python
manage.py migrate`) was tried first and deliberately abandoned: Railway's
current builder (Railpack) doesn't document `release` as a first-class
Procfile phase the way the older Nixpacks builder did, so betting a
migration step on unverified platform-specific shell/process behavior
wasn't worth it. The settings-level switch is portable, works identically
regardless of platform or how the process was invoked, and was verified
directly — `migrate`/`createcachetable` resolve to the owner role,
`runserver` and the gunicorn/`wsgi.py` entrypoint resolve to `momcare_app`,
and with `MIGRATION_DATABASE_URL` unset entirely, `migrate` correctly falls
back to `DATABASE_URL` rather than erroring — checked by directly
inspecting `settings.DATABASES` under each `sys.argv`, not by reasoning
about it on paper.

The role itself already exists in production (created independently of
this settings change, then verified rather than trusted): correct
attributes (`NOSUPERUSER`/`NOBYPASSRLS`/etc., confirmed via `pg_roles`),
grants on all 38 tables (confirmed via `information_schema.role_table_
grants`), 16 sequence grants (confirmed via `information_schema.usage_
privileges`), and default privileges covering both tables and sequences
for future migrations (confirmed via `pg_default_acl`). The pattern was
also verified end-to-end against a locally-built identical role before any
of this was trusted: login, an org-scoped list endpoint, and a cross-tenant
detail read (correctly 404s, matching the "404 never 403" rule elsewhere in
this doc) all behaved correctly.

**Rollout order matters** — `DATABASE_URL` must not point at `momcare_app`
until `MIGRATION_DATABASE_URL` exists, or the next migration has nothing to
fall back to and fails outright:

1. Confirm `MIGRATION_DATABASE_URL` is set in Railway (copy of the
   pre-switch `DATABASE_URL`, the owner role) — must happen before step 2.
2. Change `DATABASE_URL` to the `momcare_app` connection string.
3. Deploy. Watch the release logs — migrations should still succeed (they
   now resolve to `MIGRATION_DATABASE_URL` via the settings-level switch).
4. Immediately verify with the same walkthrough as this doc's own
   "Verifying a deploy properly" section below, plus specifically: sign in,
   confirm you see your own hospital's data, and confirm you do *not* get a
   500 (fails-closed RLS would show as everything returning empty or
   erroring, not as a leak).

**Incident, 2 Sep 2026 — resolved.** (Historical note: the database was on
Neon at the time this happened — see the migration note above the "Database
roles" section for the later move to Railway-hosted Postgres. The mechanism
described here — `migrate` silently falling back to the restricted role when
`MIGRATION_DATABASE_URL` is missing — is host-agnostic and applies the same
way regardless of which Postgres host the variable currently points at.)
`MIGRATION_DATABASE_URL` disappeared from Railway after step 1 had already
been done and verified the day before. Every deploy from the care-team
migration (`patients.0005_careteammembership`) onward failed at the
pre-deploy step with `psycopg.errors.InsufficientPrivilege: permission
denied for schema public` on `CREATE TABLE` — the exact signature of
`migrate` silently falling back to the restricted `momcare_app` role because
the variable it needed wasn't there. Several deploys failed silently over
hours before this was caught; nothing paged anyone, because Railway doesn't
alert on a failed deploy the way it would an app crash. Fixed at the time by
re-adding the variable from Neon's `neondb_owner` connection string (Neon
dashboard → Connect → role `neondb_owner` → copy the pooled connection
string) — **the equivalent recovery step on the current Railway-hosted
database uses whatever the owner role's connection string is there instead,
not this exact Neon-specific path.**
Confirmed resolved: the redeploy shows **Active / Deployment successful**
in Railway with all three pending migrations applied, and the health
check plus a real behavioral check both passed afterward. Root cause of
the disappearance itself was not established — worth returning to if it
happens again. **Check this variable's presence as part of any future
deploy troubleshooting before assuming the code is at fault** — a failing
migration with a permission error almost always means this, not a bug in
the migration itself.

### Email — invitations do not work without these

| Variable | Value |
|---|---|
| `DJANGO_EMAIL_BACKEND` | `momcare_platform.core.common.email_backends.ResendHTTPEmailBackend` - **see the note below** |
| `DJANGO_EMAIL_HOST` | `smtp.resend.com` |
| `DJANGO_EMAIL_PORT` | `587` |
| `DJANGO_EMAIL_USE_TLS` | `True` |
| `DJANGO_EMAIL_HOST_USER` | `resend` — the literal word |
| `DJANGO_EMAIL_HOST_PASSWORD` | The Resend API key |
| `DJANGO_DEFAULT_FROM_EMAIL` | `MomCare <noreply@momcare.solutions>` |
| `DJANGO_FRONTEND_URL` | `https://momcare.solutions` — **the base for invitation links.** Leave it as localhost and every invitation opens on the sender's own machine. |

#### Why the HTTPS backend, and not SMTP

Railway blocks outbound SMTP on every port - 25, 465, 587 and the alternates -
to stop its platform being used for spam. The symptom is not a rejection but a
`TimeoutError`: every credential is correct, the send simply never completes,
and because `mail.py` logs failures rather than raising, the portal reports an
invitation as created while nothing was ever delivered.

`ResendHTTPEmailBackend` posts to `https://api.resend.com/emails` over port 443,
which no host blocks because blocking it would break the platform itself. It
uses only the standard library.

The SMTP settings can stay as they are - they are ignored while this backend is
selected, and switching back is one variable.

---

### CORS and the refresh cookie

| Variable | Value |
|---|---|
| `DJANGO_CORS_ALLOWED_ORIGINS` | `https://momcare.solutions,https://www.momcare.solutions` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | same |
| `REFRESH_COOKIE_DOMAIN` *(via `DJANGO_REFRESH_COOKIE_DOMAIN`)* | `.momcare.solutions` — **note the leading dot** |

That leading dot is what makes the cookie work across `momcare.solutions` and
`api.momcare.solutions`. Without it the browser will not send the refresh token
to the API, and users are signed out about an hour after logging in — on some
browsers before others, which makes it look intermittent rather than broken.

### Optional

| Variable | Value |
|---|---|
| `SENTRY_DSN` | Error reporting. Without it, production failures are invisible. |
| `DJANGO_THROTTLE_AUTH_SENSITIVE` / `DJANGO_THROTTLE_AUTH_LOGIN` / `DJANGO_THROTTLE_META` | Per-IP rates, default `10/min` / `30/min` / `120/min` (Phase 1). Need `DJANGO_NUM_PROXIES` set correctly or every client shares (or forges) one bucket. |
| `DJANGO_LOGIN_FAILURE_LIMIT` / `DJANGO_LOGIN_FAILURE_WINDOW_SECONDS` | Failed logins per email per window, default 5 / 900. |
| `DJANGO_STAFF_INVITE_TIMEOUT_HOURS` | Staff invitation link lifetime, default 72 (the email quotes it). |
| `DJANGO_SIGNED_FILE_URL_MAX_AGE_SECONDS` | Signed private-file link lifetime, default 900. |
| `DJANGO_ORG_STATUS_CACHE_SECONDS` | How long a hospital's status is cached for the per-request check, default 30. |
| `DJANGO_STORAGE_*` | Object storage. **Not required to boot** — the app falls back to local disk and logs a warning. Uploaded staff photos will not survive a redeploy until this is set. |

---

## Phase 1 deploy notes

- The release step's `migrate` loads ISO countries/subdivisions and backfills `country_code`; any
  country text with no ISO match is printed in the release log. Re-list later with
  `python manage.py load_admin_areas --report-unmatched`.
- Districts for every country (optional, one-off, needs outbound access to geonames.org):
  `python manage.py load_admin_areas --geonames-admin1 https://download.geonames.org/export/dump/admin1CodesASCII.txt --geonames-admin2 https://download.geonames.org/export/dump/admin2Codes.txt`
  (GeoNames data is CC BY 4.0: keep the attribution the admin-areas endpoint returns).
- The Procfile's gunicorn access log now prints the path only (`%(U)s`). If Railway's start command
  is set in the dashboard rather than taken from the Procfile, copy the `--access-logformat` there.

## First deploy, in order

1. **Add a Postgres database on Railway** (the project previously used Neon;
   as of this revision the database runs on Railway itself instead — see the
   "Database roles" section above for what still needs re-verifying after
   that move), copy `DATABASE_URL`.
2. **Create the Railway service** from the `momcare-backend` repository.
3. **Set every required variable above.** Do this before the first build, or the
   release command fails and the logs are harder to read than they need to be.
4. **Deploy.** Watch the release phase: migrations, cache table, static files.
5. **Check health:** `GET https://<host>/` should return
   `{"status": "ok", "database": "ok"}`. It returns 503 if the database is
   unreachable, so it tests readiness rather than just that the process is up.
6. **Create a superuser** — the admin site is unreachable without one:
   `python manage.py createsuperuser`

---

## Scheduled job — required, not optional

Alerts are *raised* inside the request that recorded the reading, so that part
needs nothing scheduled. They only *climb* when this runs:

```
python manage.py escalate_alerts
```

**As often as the scheduler allows.** On Railway that is every 5 minutes (its minimum): the
`escalate-alerts` service, same repository, start command `python manage.py escalate_alerts`,
cron schedule `*/5 * * * *`, variables referencing `web` (see "What is actually deployed").
Once Celery beat runs (roadmap Phase 2) it runs every minute there instead.

Without it, alerts reach the assigned clinician and stop. An unanswered critical
alert never reaches anyone more senior — which is the feature working exactly
half way, and the half that is missing is the one that matters at 3am.

The command is idempotent and computes the correct tier from the clock, so a
scheduler that misses several runs lands on the right rung rather than advancing
one step per missed run.

---

## Scheduled job — weekly care plans (`care_plans.sweep`)

A patient's nutrition and exercise plan is written once per pregnancy week. A week starts at
12 am in the hospital location's time zone, and this job writes the new week's plan for everyone
who has readings but no plan yet — without waiting for a reading:

```
python manage.py sweep_care_plans
```

**Every 15 minutes** (cron `*/15 * * * *`). On Railway it does **not** get its own service: the existing
`ai-summary-sweep` service runs `python manage.py run_ai_sweeps` on `*/15 * * * *`, which runs this sweep and
then the AI summary refresh (below), each independent of the other's failure (see "One service for both AI
sweeps"). The Celery task `care_plans.sweep` is an alternative once a worker runs. Every 15 minutes catches each time zone's midnight within
minutes, and it is also what retries a week whose plan failed or fell back to the generic plan because
the AI service was down. Without it a plan is only written when the patient's first reading of the week
arrives, and a failed week stays on the generic plan until her condition changes.

Safe to run as often as you like: a week that already has a plan is left alone.

### One service for both AI sweeps (`run_ai_sweeps`)

`python manage.py run_ai_sweeps` runs the care plan sweep, then the AI summary refresh. If one raises, the
other still runs, and the command then exits with an error so the cron run shows as failed. Both are
idempotent, so running them every 15 minutes is cheap: a summary is rewritten only when it is missing or
older than `MOMCARE_AI_SUMMARY_REFRESH_HOURS` (default 4), so each one is still rewritten about every 4 hours
and OpenRouter cost does not change. On Railway, in the `ai-summary-sweep` service: **Settings → Deploy →
Custom Start Command** `python manage.py run_ai_sweeps` and **Cron Schedule** `*/15 * * * *`. The two
separate commands remain available.

### Plans are written by a Celery worker (`care_plans.process_assessment`)

Writing a plan means two live web searches and takes 10-20 seconds, so a reading never waits for
it: the reading is saved, then a Celery task writes (or updates) the plan after the commit, and
the app shows "your plan is being prepared" until it is there.

**This needs two things that Railway does not have yet: a Redis queue and a Celery worker.**
(The other jobs in this file are cron services that run a management command; this one is a
long-running process.) Set up, in the Railway dashboard, same project:

1. **Redis.** Project → **New** → **Database** → **Add Redis**.
2. **`web` service → Variables**: `REDIS_URL=${{Redis.REDIS_URL}}`. This is what makes `web` queue
   the plan instead of writing it inside the request (background writing is on by default only when
   `REDIS_URL` is set). Also confirm `DJANGO_OPENROUTER_API_KEY` is set on `web`.
3. **New service `care-plan-worker`**: **New** → **GitHub Repo** → this repository.
   - **Variables → Raw Editor**: the same names as `web`, one line each pointing at `web`'s value
     (`DATABASE_URL=${{web.DATABASE_URL}}`, every `DJANGO_*`, `DJANGO_OPENROUTER_API_KEY`,
     `CORS_ALLOWED_ORIGINS`, ...) plus `REDIS_URL=${{Redis.REDIS_URL}}`. Use `web`'s restricted
     `DATABASE_URL`, **not** `${{Postgres.DATABASE_URL}}` (the owner role bypasses row-level
     security), and do **not** add `MIGRATION_DATABASE_URL`.
   - **Settings → Deploy → Custom Start Command**:
     `celery -A config.celery_app worker -l info --concurrency 2`
   - No cron schedule (it runs all the time).
4. **No new service for the sweep.** Change the existing `ai-summary-sweep` service instead: **Custom Start
   Command** `python manage.py run_ai_sweeps`, **Cron Schedule** `*/15 * * * *` (see "One service for both AI
   sweeps"). The sweep needs no Celery beat.
5. Deploy `web` last (it runs the migrations, including the new row-level-security ones, through
   `MIGRATION_DATABASE_URL`).
6. Check: save a reading for a test patient with an account, then watch `care-plan-worker`'s logs for
   `Task care_plans.process_assessment[...] succeeded`, and `GET .../current-care-plan/` going from
   `"preparing": true` to the plan.

- `CARE_PLAN_GENERATE_IN_BACKGROUND` (default: on when `REDIS_URL` is set, off otherwise). Set it to
  `false` to write plans inside the request (a reading that starts a plan then takes 10-20 s). If the
  queue is unreachable at that moment the plan is also written inside the request, so a patient is
  never left without one. **With it on and no worker running**, queued plans are never written; only
  each week's first plan is rescued by the 15-minute sweep.
- Nutrition and exercise are requested at the same time (about half the waiting of one after the
  other). `CELERY_TASK_SOFT_TIME_LIMIT` (60 s) must stay above one plan's time.

---

## Scheduled job — AI summary refresh (`ai-summary-sweep`)

Patient AI summaries are rebuilt automatically when a patient is registered, when
a reading arrives and when a patient is deactivated. Changes that trigger none of
those (a new clinical note, a care-team change, new monitoring sessions) are only
picked up by this sweep:

```
python manage.py refresh_ai_summaries
```

It regenerates the summary of every active patient whose summary is missing or
older than `DJANGO_MOMCARE_AI_SUMMARY_REFRESH_HOURS` (default 4). Safe to run as
often as you like: a fresh summary is skipped. It calls OpenRouter once per
patient refreshed (more if a draft has to be shortened to the word limit), so its
cost grows with the number of active patients.

**It is a separate Railway service, not part of `web`** (a service has one start
command and one schedule, and `web` must keep serving requests). Created in the
dashboard, same repo as `web`:

1. Project **momcare** → **Add** → **GitHub Repo** → `MomCare-AI/momcare-backend`.
2. Rename it `ai-summary-sweep`.
3. **Variables → Raw Editor**: point every variable at `web`'s own value, one line
   each, for example `DATABASE_URL=${{web.DATABASE_URL}}`. Use the same names as
   `web` (all `DJANGO_*`, `CORS_ALLOWED_ORIGINS`, `DATABASE_URL`). **Do not**
   add `MIGRATION_DATABASE_URL`, and make sure `DATABASE_URL` is `web`'s restricted
   role (`${{web.DATABASE_URL}}`), not `${{Postgres.DATABASE_URL}}`, which is the
   owner role and would bypass row-level security. Delete any variable Railway
   auto-fills from the repo's example settings (`DJANGO_DEBUG`, `localhost` values).
4. **Settings → Deploy → Custom Start Command**: `python manage.py refresh_ai_summaries`
5. **Settings → Deploy → Cron Schedule**: `0 */4 * * *` (UTC).
6. Deploy. Railway does **not** run the job at deploy time; the first run is at the
   next scheduled time. To run it immediately:
   `railway ssh -- python manage.py refresh_ai_summaries`.

Check a run under the service's **Cron Runs** tab: the log ends with
`Refreshed N AI summary(ies); M failed.` N counts only summaries whose AI call
succeeded; a failed one keeps its previous summary and is counted in M.

The service lives only in the Railway dashboard, not in the repo. If the project is
ever rebuilt, recreate it from these steps.

---

## Verifying a deploy properly

A 200 from the health check means the process started. It does not mean the
system works. Check these four:

1. **Sign in** through the portal.
2. **Wait past the access-token lifetime (1 hour), then use the app.** If the
   refresh cookie is misconfigured you are signed out here, and nowhere earlier.
   This is the single most likely thing to be wrong.
3. **Sign out.** Confirm it actually clears — a cookie set with a Domain is not
   removed by a delete without one.
4. **Invite someone at a real address**, on a different network, and have them
   accept it. That is the journey this deployment exists to make possible.
