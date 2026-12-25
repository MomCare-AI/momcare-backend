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
gunicorn config.wsgi:application
```

Every gunicorn option lives in **`gunicorn.conf.py`** at the repository root, which gunicorn
loads automatically from its working directory (since Phase 2): `bind 0.0.0.0:$PORT`,
`workers 2` (`WEB_CONCURRENCY`) of 4 threads each (`GUNICORN_THREADS`, worker class `gthread`, so a slowly
arriving photo holds one thread and not half the API; up to 8 database connections), `timeout 60` (`GUNICORN_TIMEOUT`), access and error logs to
stdout, and the access-log format that prints the **path only** (`%(U)s`, never the query string
-- patient searches travel in `?search=`). The same file cuts the query string from gunicorn's
**error** log (the `PathOnly` filter, 24 Dec 2026). So a dashboard start command of plain
`gunicorn config.wsgi:application` gets exactly the same, PHI-safe settings as the Procfile.
Check what gunicorn will use with `gunicorn config.wsgi:application --print-config`.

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

> **Out of date (checked 24 Dec 2026).** Production now also runs Redis, `worker`, `beat`, `ocr-worker`, `rls-check`
> and `food-check`. `ai-sweeps` and `escalate-alerts` have no schedule any more: beat does their work, and each runs
> once per push to `main`. Background jobs are queued to the worker, not run inline. The current list and the
> after-merge routine are in `docs/HANDOFF.md` §3 and §4; the table below is kept as history.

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
  do not survive a redeploy). Phase 2's code works either way; the Railway steps that add Redis, a
  `worker` and `beat` are in "Background jobs" below and are still to be done by the user. Phase 6's
  documents and the `ocr-worker` are in "Documents and OCR" below (also user steps).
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
| `DJANGO_MOMCARE_STRICT_ONBOARDING` | `true` once the portal's onboarding form sends `date_of_birth` and `first_visit_labs` (Phase 3) and at least one emergency contact (Phase 7). Default in production: off, so the live form keeps working. |
| `DJANGO_MOMCARE_ALERT_EMAILS_ENABLED` | Phase 7: `true` turns on High-alert / escalation emails to staff and family emails (with her `family_alerts` consent). **Default in production: off** — one Resend quota is shared by every hospital (commit `da94b70`); the alert's `email_deliveries` then say "skipped_disabled". Turn on only after checking the Resend plan. |
| `DJANGO_MOMCARE_TEST_INBOX` | Phase 7: one address that receives **every** email instead of its recipient (the body names who it was for). Optional in production — set it together with the variable above to try alert emails on the live API without reaching real people, then unset it. Outside production it is the P1 test inbox (alert emails are not sent from a real mail backend without it). |
| `DJANGO_MOMCARE_PRESENCE_LINK_HOURS` | Phase 7: how long the family "I am with her" link works. Default `24`. The link opens `DJANGO_FRONTEND_URL/i-am-with-her?token=…` (a web page still to be built). |
| `DJANGO_MOBILE_REFRESH_TOKEN_DAYS` | Life of a patient-app refresh token, sliding on every refresh (Phase 4). Default `30`. |
| `DJANGO_MOMCARE_MOBILE_APP_LINK_BASE` | Where links in **patient** emails (password reset, email confirmation) open: `momcare://` (default) or a universal link such as `https://momcare.solutions/app/`. Empty = web link only. Staff emails always use `DJANGO_FRONTEND_URL`. |
| `DJANGO_MOMCARE_APP_MIN_SUPPORTED_VERSION` / `DJANGO_MOMCARE_APP_LATEST_VERSION` | Served by `GET /api/app/config/`; below the minimum the app must update. Default `1.0.0` / `1.0.0`. |
| `DJANGO_MOMCARE_APP_FEATURES_ENABLED` | Comma list of app feature switches to turn on (`band_pairing,sos,ngo_band_application,documents,family_alerts,symptom_reports`, Phase 18 `mental_health_self_screening`, Phase 19 `fetal_movements,contraction_timer,birth_plan,family_access,teleconsult`, Phase 20 `weekly_content`, Phase 21 `community_link,surveys`). Default: none. Switch one on only after its backend phase ships. |
| `SENTRY_DSN` | Error reporting. Without it, production failures are invisible. **Before Phase 13, setting it would have crashed `web` at start-up** (the settings passed `send_default_pii`, which the locked sentry-sdk 3.x refuses); fixed. Events are scrubbed of query strings, bodies, cookies, most headers, frame variables and SQL details (`core/common/observability.py`). |
| `DJANGO_MOMCARE_OPS_ALERT_EMAIL` | Phase 13: one operator address told when alert escalation stops (`check_heartbeats`). Empty = log only. Not behind `DJANGO_MOMCARE_ALERT_EMAILS_ENABLED`; at most one email per `DJANGO_MOMCARE_HEARTBEAT_ALERT_COOLDOWN_MINUTES` (60). `DJANGO_MOMCARE_HEARTBEAT_STALE_MINUTES` (10) is how old the heartbeat may get. |
| `DJANGO_MOMCARE_SLOW_REQUEST_MS` | Phase 13: requests slower than this (default `1000`) are logged again at WARNING on `momcare_platform.slow_requests` (path only). `0` turns it off. |
| `DJANGO_MOMCARE_DATA_EXPORT_HOURS` / `DJANGO_THROTTLE_DATA_EXPORT` | Phase 13: her data export file lives 24 h; 5 exports a day per account. |
| `DJANGO_MOMCARE_NOTIFICATION_RETENTION_DAYS` | Phase 13: `prune_notifications` removes notifications read more than this many days ago (default `180`). |
| `DJANGO_MOMCARE_PRINTOUT_HOURS` | Phase 18: an antenatal card or discharge summary PDF can be downloaded for this many hours (default `24`); `cleanup_media` (hourly beat; the `cleanup_media` command where there is no beat) then removes its bytes. |
| `DJANGO_MOMCARE_VIDEO_PROVIDER` | Phase 19 teleconsult: `jitsi` (default) or `none` (no link; the clinician phones her). |
| `DJANGO_MOMCARE_VIDEO_JITSI_BASE_URL` | Phase 19: where `jitsi` video rooms live (default `https://meet.jit.si`, **a public third-party demo service**: anyone holding a link can join, calls are not end-to-end encrypted by default, the first participant may be asked to sign in, embedding is limited). Point it at a self-hosted Jitsi or a contracted provider before real clinical use. |
| `DJANGO_MOMCARE_FAMILY_INVITE_HOURS` / `DJANGO_MOMCARE_FAMILY_MAX_GRANTS` | Phase 19: a family invitation link works 72 hours; a woman may have at most 5 family members invited or active at a time. |
| `DJANGO_MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED` | Phase 20: when `true`, a content version (tip, weekly content, consent text, email wording, danger-sign wording, crisis helplines) must be approved by a **different** platform admin from its author and submitter. Default `false` while the live system has one platform admin; set `true` as soon as a second admin exists, before real use. |
| `DJANGO_MOMCARE_CONTENT_AUDIO_MAX_BYTES` | Phase 20: the largest weekly-content recording the console accepts (default 10 MB). |
| `DJANGO_MOMCARE_ROUTING_OSRM_URL` | Phase 22: a **self-hosted** OSRM server (`http://osrm.internal:5000`) for road-routed ambulance ETAs. Empty (default) = the straight-line estimate (distance × `DJANGO_MOMCARE_ROUTING_ROAD_FACTOR` 1.4 at `DJANGO_MOMCARE_ROUTING_DEFAULT_SPEED_KMH` 30 km/h, both builder's calls), labelled `estimate: true` in every answer. The public OSRM demo server is **not** for production use (its usage policy); do not point this at it. Only two coordinate pairs are sent; a failure falls back to the straight line (`fallback_reason: provider_unavailable`). |
| `DJANGO_MOMCARE_AMBULANCE_POSITION_RETENTION_DAYS` / `DJANGO_MOMCARE_AMBULANCE_POSITION_STALE_MINUTES` | Phase 22: a finished emergency's GPS fixes are deleted after 30 days (first and last kept) by `prune_ambulance_positions`; a fix older than 5 minutes is shown `stale` with its ETA. |
| `DJANGO_MOMCARE_TRAINING_EXPIRY_WARNING_DAYS` | Phase 22: a crew certificate expiring within this many days (default 30) shows as expiring and opens a `certification_expiring` NGO task. |
| `DJANGO_MOMCARE_COMMUNITY_LINK_CODE_MINUTES` | Phase 21: how long the six-digit "link my NGO record" code a field worker shows her stays usable (default 15; single use, throttled like sign-in). Keep it short: six digits are guessable at scale. |
| `DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED` | Phase 23 **break-glass**: `true` switches the admin IP allow-list off whatever rules the console holds (a platform admin locked out by a wrong rule sets this on Railway, signs in, fixes the rule, and removes it again). Default `false`; with no active rule nothing is enforced anyway. |
| `DJANGO_MOMCARE_AUTH_EVENT_RETENTION_DAYS` | Phase 16: sign-in events (`AuthEvent`, the security centre's raw data) are deleted after this many days by `prune_auth_events` (default `90`). |
| `DJANGO_CACHE_MAX_ENTRIES` | Phase 13: the database cache's size before it culls (default `100000`; Django's own 300 let a cull delete the escalation heartbeat and deadlocked under load). Irrelevant once Redis is the cache. |
| `DJANGO_FATSECRET_CLIENT_ID` / `DJANGO_FATSECRET_CLIENT_SECRET` | Phase 14: food search through the FatSecret Platform API (OAuth 2.0 client credentials, scope `basic`). Both empty = the local USDA SR28 table answers and every search response says `provider: "local"`, `fallback_reason: "no_api_key"`. FatSecret's developer console can restrict API calls to registered IP addresses and Railway's egress IP is not fixed: check that setting before relying on it (a refused call falls back to the local table, `provider_unavailable`). Read FatSecret's terms on storing its data before enabling it: an entry stores the nutrient numbers she logged. |
| `DJANGO_USDA_FDC_API_KEY` | Food search through USDA FoodData Central (free, public-domain data). Asked after FatSecret (if keyed) and before the local SR28 table; empty = not asked at all (the public `DEMO_KEY` is deliberately not used: its shared per-IP limit would refuse most searches). **Get a key:** open `https://fdc.nal.usda.gov/api-key-signup` (or `https://api.data.gov/signup/`: the same api.data.gov key; name + email, it arrives by email at once; api.data.gov's default limit is 1,000 requests an hour). **Set it:** Railway → project → `web` service → Variables → New Variable `DJANGO_USDA_FDC_API_KEY` = the key → Deploy (only `web` serves food search; the worker does not need it). **Check it:** as an enrolled patient, `GET /api/my-nutrition/foods/?q=lentils` should answer `provider: "usda_fdc"`, `fallback_reason: null`; `provider: "local"` with `provider_unavailable` means the call failed (look for `Food search provider usda_fdc unavailable:` in the `web` logs, which name the failure, never the key). Searches and foods are cached (6 h / 24 h) in the Django cache; a 429 pauses FDC for 5 minutes. Live calls were never made from the build sandbox: this check on Railway is the first live verification. |
| `DJANGO_MOMCARE_MEAL_RECOGNITION_ENGINE` | Phase 14 meal photos: `ai_vision` (the **default when `DJANGO_OPENROUTER_API_KEY` is set** -- nothing new to add on Railway: the existing key turns it on), `none` (no guess, the default without a key; set it explicitly to switch recognition off while keeping the key) or `fake` (tests/dev only). `ai_vision` sends her photo -- only the image and a fixed prompt, nothing that names her -- to OpenRouter **only when she has granted the `ai_meal_recognition` consent** in the app; the model names the foods and grams, the nutrients come from the food tables. Without a job broker it runs inside the upload request (up to 30 s; gunicorn's 60 s timeout covers it); with `REDIS_URL` it runs on the `ai` queue (the existing AI worker). **Check it:** as an enrolled patient who granted the consent, upload a meal photo to `POST /api/my-nutrition/photos/` -- `analysis.status` should be `done` with items; `failed` means look for `Meal photo ...: recognition failed` in the logs (never the image or the answer). |
| `DJANGO_MOMCARE_MEAL_VISION_MODEL` | Phase 14: the OpenRouter model that looks at meal photos (default `google/gemini-3.8-flash`; `gemini-2.5-flash` was retired by OpenRouter in Dec 2026). Must accept images. Separate from the AI summary model (`AIProviderConfig`), which the platform admin may set to a text-only model. |
| `DJANGO_THROTTLE_ASSISTANT`, `DJANGO_THROTTLE_ASSISTANT_PLUS`, `DJANGO_MOMCARE_MEAL_SCANS_FREE`, `DJANGO_MOMCARE_MEAL_SCANS_PLUS` | MomCare Plus (26 Dec 2026): assistant questions (`3/day`, `30/day`; always written `N/day`) and meal scans (`1`, `10`) in 24 hours, free and with Plus. Nothing to set for the defaults. |
| `DJANGO_THROTTLE_AUTH_SENSITIVE` / `DJANGO_THROTTLE_AUTH_LOGIN` / `DJANGO_THROTTLE_META` | Per-IP rates, default `10/min` / `30/min` / `120/min` (Phase 1). Keyed on the client address DRF trusts after `DJANGO_NUM_PROXIES` proxies. |
| `DJANGO_THROTTLE_AUTH_REFRESH` | Per-IP rate of `POST /api/auth/refresh/`, default `300/min`. The web app refreshes on every page load and a hospital's staff share one address, so it has its own scope: under the default anonymous allowance (100 a day per address) a hospital locked itself out of reloading for hours. |
| `DJANGO_THROTTLE_DEVICE_UPLOAD` / `DJANGO_THROTTLE_DEVICE_STATUS` | Per paired band (Phase 5), default `120/hour` window uploads / `60/hour` status pings. |
| `DJANGO_NUM_PROXIES` | Proxies in front of `web`. **Production defaults to `1`** (Railway's one edge proxy) since Phase 2, so the per-IP throttles cannot be dodged with a forged `X-Forwarded-For` even if this was never set. Raise it only if a CDN is added in front. |
| `REDIS_URL` | `${{Redis.REDIS_URL}}` once Redis exists (see "Background jobs" below). Unset = every job runs inline in `web`, exactly as before Phase 2. Only `redis://`/`rediss://` count; `memory://` means "no broker". |
| `DJANGO_BACKGROUND_JOBS` | Kill switch, default `true`. `false` runs every job inline again while keeping Redis (cache, health). Has no effect without Redis. |
| `DJANGO_DB_POOL` | `true` turns on Django's built-in psycopg connection pool (and forces `CONN_MAX_AGE=0`; the two cannot be combined). Off by default. `DJANGO_DB_POOL_MIN_SIZE` / `_MAX_SIZE` / `_TIMEOUT` default 1 / 4 / 10 s, **per process**: 2 gunicorn workers + 2 Celery children at max 4 = up to 16 connections. `CONN_HEALTH_CHECKS` is always on. |
| `DJANGO_MOMCARE_AI_SUMMARY_READING_REFRESH_HOURS` | A reading regenerates the AI summary only if the final risk level changed or the summary is older than this, default 24. |
| `DJANGO_MOMCARE_AI_SUMMARY_COALESCE_SECONDS` | With a broker, how long a summary job waits to collect a burst of readings for one patient, default 60. |
| `DJANGO_LOGIN_FAILURE_LIMIT` / `DJANGO_LOGIN_FAILURE_WINDOW_SECONDS` | Failed logins per email per window, default 5 / 900. |
| `DJANGO_STAFF_INVITE_TIMEOUT_HOURS` | Staff invitation link lifetime, default 72 (the email quotes it). |
| `DJANGO_SIGNED_FILE_URL_MAX_AGE_SECONDS` | Signed private-file link lifetime, default 900. |
| `DJANGO_ORG_STATUS_CACHE_SECONDS` | How long a hospital's status is cached for the per-request check, default 30. |
| `DJANGO_STORAGE_*` | Object storage. **Not required to boot** — the app falls back to local disk and logs a warning. Uploaded staff photos will not survive a redeploy until this is set. |
| `DJANGO_MOMCARE_MEDIA_STORAGE` | Where Phase 6 documents live: `default` (the bucket; production's choice when `DJANGO_STORAGE_*` is set), `database` (Postgres; production's choice without a bucket), `local` (container disk -- **lost on every redeploy and invisible to the OCR worker**; dev only). |
| `DJANGO_MOMCARE_MEDIA_LINK_MAX_AGE_SECONDS` | Document download link lifetime, default 300. |
| `DJANGO_MOMCARE_MEDIA_UNATTACHED_HOURS` / `DJANGO_MOMCARE_MEDIA_DELETE_GRACE_DAYS` | Unsaved pre-fill uploads expire after 24 h; deleted documents' bytes are purged after 30 days. |
| `DJANGO_MOMCARE_OCR_ENGINE` | `easyocr` (default in production) or `fake` (development only; never set it in production). |
| `DJANGO_MOMCARE_OCR_MODEL_DIR` / `DJANGO_MOMCARE_OCR_DOWNLOAD_MODELS` | The `ocr-worker`'s EasyOCR weights directory, and whether it may download missing weights at runtime (default `false`; the build step downloads them). |
| `DJANGO_THROTTLE_DOCUMENT_UPLOAD` | Document/lab-report uploads per user (Phase 6), default `60/hour`; reading lists is not counted. |
| `DJANGO_MOMCARE_OCR_ATTENTION_THRESHOLD` | Fields below this confidence are flagged for the person checking the form, default `0.75`. |
| `DJANGO_MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED` | Phase 9: `true` makes every platform-admin endpoint (console, AI config, device models) refuse a session that did not pass two-factor sign-in (403 `mfa_required`). **Default off, production included**, so the live platform admin — who has no authenticator yet — is not locked out by a deploy. Before turning it on: sign in as each platform admin, enrol at `/api/auth/mfa/setup/` + `/confirm/`, store the recovery codes, sign out and back in with a code. An account that has enrolled always needs a code to sign in, whatever this says. Lost authenticator and all recovery codes (the two-factor tables are deliberately not in Django admin): open `uv run python manage.py shell` on `web` and run `with bypass_rls(): mfa.disable(User.objects.get(email="…"))` (imports: `core.common.rls.bypass_rls`, `core.users.mfa`, `core.users.models.User`); the account then signs in with its password and can enrol again. |
| `DJANGO_MOMCARE_EMERGENCY_ACCEPT_MINUTES` | Phase 10B (D15): minutes an emergency transport request waits for an NGO to accept before her hospital is told to arrange transport, default `10`. A product number to confirm with the NGOs. Needs `escalate_unaccepted_emergencies` running (below). |
| `DJANGO_MOMCARE_EMERGENCY_GRANT_MAX_HOURS` | Phase 10B: hard cap on the responding NGO's access to her location and callback number, default `12`. Access normally ends when the case closes or is cancelled; this only stops a case left open by mistake from sharing her location indefinitely. |
| `DJANGO_MOMCARE_MFA_ISSUER` | Phase 9: the name an authenticator app shows beside the code, default `MomCare`. |
| `DJANGO_MOMCARE_OCR_HEARTBEAT` | Phase 9: `true` on **`beat` and `web`** once the `ocr-worker` service runs: beat then sends `ocr.heartbeat` to the `ocr` queue every minute and the console's System Health shows the OCR worker's last sign of life. Off by default: without an OCR worker the heartbeats would pile up in Redis. |

---

## Phase 1 deploy notes

- The release step's `migrate` loads ISO countries/subdivisions and backfills `country_code`; any
  country text with no ISO match is printed in the release log. Re-list later with
  `python manage.py load_admin_areas --report-unmatched`.
- Districts for every country (optional, one-off, needs outbound access to geonames.org):
  `python manage.py load_admin_areas --geonames-admin1 https://download.geonames.org/export/dump/admin1CodesASCII.txt --geonames-admin2 https://download.geonames.org/export/dump/admin2Codes.txt`
  (GeoNames data is CC BY 4.0: keep the attribution the admin-areas endpoint returns).
- The Procfile's gunicorn access log now prints the path only (`%(U)s`). Since Phase 2 that format
  lives in `gunicorn.conf.py`, which gunicorn loads on its own, so a dashboard start command needs
  nothing copied into it.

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
   `{"status": "ok", "database": "ok", ...}` (plus the Redis/worker/escalation/AI report). It returns 503 if the database is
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
Once the `beat` service runs (Phase 2, "Background jobs" below) beat runs the same sweep every
minute and the cron is deleted -- **only after** `/health/` shows `escalation.age_seconds` under
~90 with the cron paused. Both write the escalation heartbeat that `/health/` reports.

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

### Band "no data" check (`check_device_offline`, Phase 5)

`python manage.py check_device_offline` opens a "no data for 4 hours" notice for her and a `device_offline`
notification for her hospital, once per silence. Beat runs it as `monitoring.check_device_offline` every
15 minutes once the `beat` service exists; until then it needs a cron (`*/15 * * * *`) only when real bands
are paired — with no paired bands it does nothing. Idempotent, runs under `bypass_rls()`.

### NGO field tasks (`generate_ngo_tasks`, Phase 10A)

`python manage.py generate_ngo_tasks` opens NGO coordinator tasks: a lent band with no sync for over 4 hours,
a band with 2+ low-battery episodes in 7 days, a loan due back within 3 days. Beat runs it as
`bands.generate_ngo_tasks` every 15 minutes once the `beat` service exists; until then it needs a cron
(`*/15 * * * *`) only once NGOs have bands on loan. Idempotent (one open task per band and kind), runs under
`bypass_rls()`. No new environment variable. Migrations add the NGO tables and change two existing RLS policies
(`users_user`, `monitoring_device`); the restricted `momcare_app` role picks up the new tables through its
default privileges, so no grant is needed. Run `scripts/verify_rls.py` after the deploy's migrate, as usual.

### Unaccepted emergencies (`escalate_unaccepted_emergencies`, Phase 10B)

`python manage.py escalate_unaccepted_emergencies` tells the hospital (its administrators and her care team, in
the portal) to arrange transport for every emergency request no NGO accepted within
`DJANGO_MOMCARE_EMERGENCY_ACCEPT_MINUTES` (default 10); with no hospital (an SOS before enrolment) it tells her
to call her local emergency number. Beat runs it as `emergencies.escalate_unaccepted` every minute once the
`beat` service exists. **Until then it needs a cron**, like `escalate_alerts` (Railway's shortest interval is
5 minutes, so the hand-off can come up to 5 minutes late): `*/5 * * * * python manage.py
escalate_unaccepted_emergencies`, variables referencing `web`. A request that no NGO covers, or that every NGO
declines, is handed to the hospital at once without waiting for the command. Idempotent (each case once), runs
under `bypass_rls()`. Migrations add the emergency and outreach tables and change one existing policy
(`organization_notification` gains the NGO clause); the restricted role picks the new tables up through its
default privileges. Run `scripts/verify_rls.py` after the deploy's migrate.

### Patient transfer (Phase 11)

No new environment variable, command or cron. Migrations add the four transfer tables (`transfers_*`, RLS: a
transfer is visible to exactly its two hospitals; the sender's history copy to the sender only; the event, copy
and copy-item tables are append-only by trigger), `alerts_alert.ladder_started_at`, and new notification / alert
event choices. The restricted `momcare_app` role picks the new tables up through its default privileges. Run
`scripts/verify_rls.py` after the deploy's migrate (it now also transfers a patient between two scratch
hospitals and checks the sender sees nothing of her afterwards). A transferred patient's app gets one 401 on its
current access token (the token still names the old hospital) and recovers on its normal refresh.

### Reports and exports (Phase 12)

No new cron or service. New dependency `reportlab` (PDF exports; pure Python, installed by `uv sync` with the
main dependencies). Migrations add `reports_reportexport` and `reports_populationinsight` (RLS on
`organization_id`, fail-closed) and a `report_export` category on `media_mediaasset`; the restricted role picks
the tables up through its default privileges. Run `scripts/verify_rls.py` after the migrate.

- Export files live in the documents storage (`MOMCARE_MEDIA_STORAGE`; Postgres until a bucket exists) and are
  removed by the existing `media.cleanup` beat / `cleanup_media` command after
  `DJANGO_MOMCARE_REPORT_EXPORT_HOURS` (default 24). With no broker they are built inside the request.
- With a worker: `reports.build_export` runs on the `default` queue, `ai.population_insight` on `ai`.
- Optional: `DJANGO_THROTTLE_REPORT_EXPORT` (default `30/hour` per user),
  `DJANGO_MOMCARE_POPULATION_INSIGHT_RETRY_MINUTES` (default 15).
- The population insight sends only aggregate counts to OpenRouter (the existing key); without a key it answers
  with a plain-statistics paragraph.

### Band versions, cuff calibration and the approved-model list (Phase 15)

No new setting, cron or service. Migrations: `monitoring.0026` adds version columns to `monitoring_device`,
`validated_firmware` to the band catalogue, the new `monitoring_devicemodelvalidation` (platform reference data, no
RLS) and `monitoring_devicecalibrationcheck`, and **one column on the hot readings table**
(`monitoring_vitalreading.device_firmware`, `varchar NOT NULL DEFAULT ''`: a constant default, so Postgres 11+ adds
it without rewriting the table); `monitoring.0027` puts the calibration table under RLS (fail-closed);
`platform_admin.0004` only widens a choice list. The restricted role picks the tables up through its default
privileges. Run `scripts/verify_rls.py` after the migrate.

- The band-model catalogue's `clinically_validated` is now set only through the console's validations (with
  evidence). Entries already marked validated before this release keep their meaning (any firmware) until an
  admin revokes them: check the console's Device Models list once after the deploy.
- `manage.py replay_band_recording` reads a file and touches no database; it is for the team's workstation (runbook
  `docs/band-hardware-runbook.md`), not a production job.

### Push notifications to the app (22 Dec 2026)

The app's phone notification "Your care team replied" is sent through Firebase Cloud Messaging. Two variables on
the **`web`** service (and the **`worker`**, if one runs: the push job uses the `email` queue, no new service):

| Variable | Value |
|---|---|
| `DJANGO_FCM_SERVICE_ACCOUNT_JSON` | The **whole** service-account key file, pasted as one value (it is JSON; Railway keeps the line breaks). |
| `DJANGO_FCM_PROJECT_ID` | The Firebase project id (Project settings, General). Optional: empty = the `project_id` inside the JSON. |

How to get the key (the owner does this and pastes it into Railway; never into chat, git or `.env.example`):
Firebase console, the MomCare project, gear icon, **Project settings**, **Service accounts**, **Generate new private
key**, confirm. A `.json` file downloads; open it, copy everything, paste it as the value of
`DJANGO_FCM_SERVICE_ACCOUNT_JSON`, then delete the downloaded file. To replace a leaked key: generate a new one, paste
it, and delete the old key in Google Cloud console (IAM, Service accounts, the firebase-adminsdk account, Keys).

Without the variables push is simply off: nothing is sent, nothing fails, one INFO line `Push notifications are off`
per process. With them, each push logs one line of counts and HTTP status codes; the key, the access token and the
phones' tokens are never logged. Check after setting them: sign in on the app, send a message, reply from the
portal, and the phone should show "Your care team replied".

### Plans and billing, AI usage, security centre, bulk onboarding, compliance (Phase 23)

**Migrations:** `billing.0001` (`billing_plan` -- platform catalogue, **no RLS**; `billing_subscription`,
`billing_invoice` -- RLS on `organization_id`; CHECKs: a trial has an end, an issued invoice carries its number,
subtotal and issue time; one live invoice per hospital-month), `bulk_import.0001` (`bulk_import_importjob`, RLS),
`platform_admin.0006` (`platform_admin_platformadminiprule` -- **platform-only** RLS; `platform_admin_retentionsetting`
-- no RLS), `media.0010`, `notifications.0015`, `reports.0006`, `users.0014` (choice lists only). All new tables are
empty. Run `scripts/verify_rls.py` after the migrate (new checks: the three tenant tables scoped 0 / own 1 / NGO 0,
the IP rules platform-only, the plan and retention tables without RLS by design).

- **No new service, cron or required variable.** Usage, the AI and security dashboards and the retention list are
  computed on read; invoices are drafted and issued by a person in the console.
- **Billing never limits care:** subscriptions start empty (no hospital has one); nothing checks a plan, a status or
  an unpaid invoice in any request. To start billing: create plans, then set each hospital's subscription (a trial
  gets the plan's trial days), then after a month ends draft and issue its invoice (the hospital admin is told in-app).
  Payment is marked by hand: **no payment gateway is connected**, and invoices are records, not tax invoices.
- **Admin IP allow-list:** nothing is enforced until a platform admin adds an active rule. Add your own network first
  (the console refuses a rule that would shut out your current address unless `confirm_lockout`); behind Railway the
  address is read through `DJANGO_NUM_PROXIES` (1) -- check `status.your_address` in `GET
  /api/platform-admin/security/ip-rules/` matches your public IP **before** adding the first rule. **Break-glass:**
  `DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED=true` on `web` (redeploy), fix the rule, then remove it.
  The allow-list also closes `/admin/` (and its login page) to every other network while enforced.
- **Two-factor for hospital and NGO administrators** is now available (opt-in, `/api/auth/mfa/…`). The
  `DJANGO_MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED` switch still concerns platform admins only.
- **Bulk onboarding** (new switchable key `bulk_import`, on after the deploy): a hospital admin uploads a CSV (≤ 1 MB,
  ≤ 200 rows), reads the dry run, then runs it. Staff invitations go through the normal mailer (one email per row).
  **New patients' AI summaries and weekly care plans are written by the existing `ai-sweeps` cron** (every 15
  minutes), not during the import -- nothing to add; without that cron they would wait for the next reading.
- **Retention:** every period keeps its environment value until a platform admin changes it in the console
  (`/api/platform-admin/retention/`, audited, within code bounds); the prune commands and `cleanup_media` read the
  value in force at each run. Fixed rules (clinical records, audit logs, 24-hour unsaved uploads) cannot be changed.
- **Exports:** hospital admins can export the access log (`audit_log`, CSV) and the consent report; the console can
  export its own activity log. All leave by 5-minute signed links and expire with the `report_exports` period
  (`cleanup_media`, hourly beat; the command where there is no beat).
- **Check once after the deploy (read-only):** as the platform admin `GET /api/platform-admin/security/ip-rules/`
  (200, `status.enforced: false`, `your_address` = your public IP), `GET /api/platform-admin/ai-usage/` (200; if
  `totals.calls_with_cost` is 0 while calls exist, OpenRouter is not reporting cost -- see Phase 16's check),
  `GET /api/platform-admin/retention/` (200, every `source` `environment` or `code`); as a hospital admin
  `GET /api/organization/me/subscription/` (200, `subscription: null`) and `GET /api/bulk-imports/templates/` (200).

### NGO field work, community referrals and feedback surveys (Phase 21)

**Migrations:** `community.0001–0002` (`community_communitymember`, `…communityconsent`, `…communityconsentevent`,
`…visitchecklist`, `…homevisit`, `…screeningresult`: RLS on `app.current_ngo_id`; `…communityreferral`: RLS on its NGO
**or** its receiving hospital; `…communityreferralevent`: via its referral; `…communityreferrallink`: **hospital-only**;
triggers: consent events, screenings, referral events and links append-only, home visits immutable except their
one-time de-identification), `bands.0003` (`NgoTask.device` nullable + `community_member`/`referral`, CHECK exactly
one subject -- every existing row has a band, so it validates at once), `outreach.0003–0004` (`outreach_survey`,
`outreach_surveyresponse`: RLS on the NGO, responses append-only), `notifications.0013` (choice lists only). Run
`scripts/verify_rls.py` after the migrate (new checks: each NGO table its NGO's only, a referral exactly its two
tenants, the link hospital-only, the triggers; the "NGO session reads zero rows of every hospital table" check now
includes the link).

- **No new service, cron or periodic job.** Field sync is a normal request; NGO tasks for a referral the woman did
  not attend, or a danger sign without a referral, are opened when that happens (no sweep).
- **New variable:** `DJANGO_MOMCARE_COMMUNITY_LINK_CODE_MINUTES` (default 15). The NGO-side consent wording versions
  are code (`MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS`, `2026-12-04`); the wording ships in the field app and her app.
- **New switchable key** `community_referrals` (on after the deploy: no row = on): a hospital that switches it off
  is no longer offered to NGOs and its referral inbox answers 403. Her app shows "Link my NGO record" and surveys only
  once `community_link` / `surveys` are in `DJANGO_MOMCARE_APP_FEATURES_ENABLED`.
- **Field workers:** NGO admins invite them from the NGO portal (`role: ngo_field_worker`); the invitation opens the
  app through `MOMCARE_MOBILE_APP_LINK_BASE` (the NGO reset page underneath), so that setting must be the field app's
  link base too. A field worker can sign in to nothing but the field app's endpoints.
- **New email:** `ngo_field_worker_invitation` (overridable wording, required `{links}`), through the normal mailer.
- **Check once after the deploy (read-only):** `GET /api/ngo/hospitals/?purpose=referral` as an NGO admin lists the
  approved hospitals; `GET /api/community-referrals/` as a hospital admin answers 200 with no results;
  `GET /api/patients/dashboard-kpis/` carries `community_referrals_pending: 0`.

### NGO operations: camp screening, supplies, ambulance GPS and ETA, rota, training, impact report (Phase 22)

**Migrations:** `community.0003` (`community_screeningresult` gains `camp` and a `camp` context, `member` nullable for an
anonymous camp walk-in -- two CHECKs; `community_communityreferral.screening`), `supplies.0001–0002`
(`supplies_supplyitem`, `supplies_stockmovement`: RLS on `app.current_ngo_id`; the ledger append-only by trigger),
`emergencies.0003–0004` (`emergencies_ambulanceposition`: RLS = the owning NGO through a **live access grant** or the
case's hospital while the vehicle is committed, UPDATE refused, DELETE only through the bypass; `emergencies_crewshift`,
`emergencies_trainingrecord`: RLS on the NGO; `crewmember.user`, `emergencycase.eta_provider` /
`community_referral` and choice lists), `bands.0004` (`NgoTask.supply_item` / `training_record`; the one-subject CHECK
replaced by exactly-one-of-four -- every existing row has one subject, so it validates at once), `locations.0006`
(`locations_location.latitude/longitude`, nullable, a pair CHECK -- a constant-free nullable column, no table rewrite),
`notifications.0014` (choice lists only). Run `scripts/verify_rls.py` after the migrate (new checks: supplies, rota and
training NGO-only; the fixes shared only while her location is; the ledger and fix triggers).

- **New periodic job (optional):** `prune_ambulance_positions` (daily is plenty; beat
  `emergencies.prune_ambulance_positions` where a worker runs). Without it, fixes are simply kept longer -- nothing
  breaks. Production's beat runs it every night (21:40 UTC).
- **`generate_ngo_tasks` now also opens/closes `low_stock` and `certification_expiring` tasks.** It is a beat task
  (every 15 minutes) and a command; production's beat runs it. The low-stock
  and expiring lists (`/api/ngo/supplies/low-stock/`, `/api/ngo/training-records/expiring/`) are computed on read and
  work without it.
- **New variables (all optional):** `DJANGO_MOMCARE_ROUTING_OSRM_URL` (empty = labelled straight-line estimates),
  `DJANGO_MOMCARE_ROUTING_ROAD_FACTOR`, `DJANGO_MOMCARE_ROUTING_DEFAULT_SPEED_KMH`,
  `DJANGO_MOMCARE_AMBULANCE_POSITION_RETENTION_DAYS`, `DJANGO_MOMCARE_AMBULANCE_POSITION_STALE_MINUTES`,
  `DJANGO_MOMCARE_TRAINING_EXPIRY_WARNING_DAYS`. No key, no account, no new service.
- **Hospital admins** set each branch's coordinates (`PUT /api/locations/{id}/coordinates/`); until then an ambulance
  taking a woman there answers `destination_not_located` (the ETA to her pickup still works).
- **Crew app:** an NGO admin links a crew member to a field-worker account (`PATCH /api/ngo/crew/{id}/ {user}`); that
  account's field app then posts positions while its ambulance is on a case.
- **Check once after the deploy (read-only):** as an NGO admin `GET /api/ngo/supplies/` (200, empty), `GET
  /api/ngo/rota/` (200), `GET /api/ngo/reports/impact/` (200, `sdg_context.indicators` both `not_computable`).

### Content, weekly content, announcements and support desk (Phase 20)

**Migrations:** `content.0001–0002` (`content_contentversion` and its trigger: a version is immutable once submitted,
never deleted, a published consent text never leaves `published`; **no RLS by design** -- platform content),
`guidance.0004–0005` (`guidance_weeklycontent`, no RLS, and its seed: 19 sourced weeks), `support.0001–0002`
(`support_announcement`, `support_announcementdismissal` -- no RLS; `support_supportticket`,
`support_supportmessage` -- RLS on the requester's hospital **or** NGO, an internal note hidden from every tenant
session, messages append-only except a redaction), `media.0009`, `notifications.0012`, `platform_admin.0005` (choice
lists only). Run `scripts/verify_rls.py` after the migrate (new checks: tickets and messages per tenant, the internal
note only through the bypass, the message and content triggers, the four tables without RLS by design).

- **No new service, cron or periodic job.** Announcements are computed on read; nothing is fanned out.
- **New variable:** `DJANGO_MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED` (default off: one admin can draft, approve and
  publish, every step audited). Turn it on once a second platform admin exists.
- **New switchable key** `weekly_content` (on after the deploy: no row = on); her app shows it only once
  `weekly_content` is in `DJANGO_MOMCARE_APP_FEATURES_ENABLED`.
- **Emails:** the overridable emails (staff/NGO invitations, password reset, verification code, hospital and NGO
  decisions, her appointment reminder) now render through templates; with nothing published their text is
  byte-for-byte what it was (checked against a snapshot of every variant). The alert, family and ops emails are not
  templates at all and cannot be overridden. A new email -- `support_ticket_reply` -- goes to a requester when the
  platform team answers (reference and subject only, never the reply) through the normal mailer.
- **Before any helpline is shown:** nothing is seeded. A platform admin enters a country's crisis numbers through the
  content console (with where and when each was confirmed) and publishes them; until then her app shows her
  hospital's phone only. **Do not publish an unconfirmed number.**
- **Recordings:** no Urdu recording exists yet; the audio slot fills when a platform admin uploads one (MP3/M4A/OGG,
  console only) and it is approved. The files live in the configured media storage like every document
  (`MOMCARE_MEDIA_STORAGE`); without a bucket they are rows in the database (about 1 MB per minute of speech).
- **Platform admins' notifications:** support requests and replies reach them at `/api/platform-admin/notifications/`
  (the console must show that feed; no email is sent to the platform team).
- **Check once after the deploy (read-only):** `GET /api/meta/consent-texts/` answers 200 listing each purpose's code
  version with `source: app`; `GET /api/platform-admin/content/` lists six kinds; `GET /api/announcements/` answers
  200 with no results.

### Patient-app companions, family access, teleconsult (Phase 19)

**Migrations:** `companion.0001–0002` (`companion_fetalmovementlog`, `companion_contractionsession`,
`companion_birthplan`; RLS on `organization_id`), `family.0001` (`family_familyaccessgrant`: **no RLS by design**,
user-keyed like `users_authsession`), `appointments.0003` (video columns on slots and appointments with defaults, and
a CHECK that a video appointment carries her acknowledgement -- every existing row is `in_person`, so it validates at
once), `patients.0033`, `notifications.0011`, `users.0013` (choice lists only). New tables are empty; nothing is
backfilled. Run `scripts/verify_rls.py` after the migrate (new checks: the three companion tables scoped 0 / own 1, a
birth-plan draft reachable only through the bypass, the family grant table without RLS).

- **No new service, cron or periodic job.** Everything is computed on read or written by a request.
- **New switchable keys** (on after the deploy: no row = on): `fetal_movements`, `contraction_timer`, `birth_plan`,
  `family_access`, `teleconsult` (needs `appointments`). Her app shows each only once its key is also in
  `DJANGO_MOMCARE_APP_FEATURES_ENABLED`. Recommended order: `fetal_movements,contraction_timer,birth_plan` first;
  `family_access` once the app's family mode is released; **`teleconsult` only after the video base URL points at a
  self-hosted or contracted service** (the default public meet.jit.si is for demos; every join response says so).
- **Family accounts:** a new role `family_member` (seeded in Phase 16) is now created by her invitations: passwordless,
  no tenant, `portal: family_app`. Its invitation email opens the app through `DJANGO_MOMCARE_MOBILE_APP_LINK_BASE`
  (`momcare://family-invite?invitation=…&token=…`); with that variable empty the email carries the invitation id and
  code for the app to take instead (there is no web page for it). The email goes through the normal mailer (like a
  staff invitation), not behind `DJANGO_MOMCARE_ALERT_EMAILS_ENABLED`.
- **Behaviour the live portal will see:** appointments and slots gain `mode` (`in_person` for every existing one) and
  appointments `join_window` (null when in person); the appointment reminder of a video appointment says "open the
  app to join" instead of the place. Her `GET /api/my-consents/` lists one more purpose (`family_access`), and
  `/api/my-notifications/` also serves family accounts their own feed.
- **Audit:** her new my-* routes and every family read (`/api/family/…`) are audited; each join-link fetch writes an
  `appointment-video-link` audit row (never the link).
- **Check once after the deploy (read-only):** `GET /api/meta/fetal-movement-guidance/` answers 200 with
  `kick_count_limit: null`; with the app switches still off nothing else is visible to her app.

### Birth, postnatal care, EPDS/PHQ-9, printouts (Phase 18)

**Migrations:** `patients.0032` (discharge columns on `patients_pregnancy`, all nullable/blank -- no backfill),
`delivery.0001–0002` (`delivery_birthrecord`, `delivery_newborn`; RLS), `visits.0003` (postnatal columns on
`visits_clinicalvisit`, blank defaults), `mental_health.0001–0002` (screenings and follow-ups; RLS and an append-only
trigger reusing `momcare_refuse_change_except_tenant()`), `reports.0004–0005` (`reports_patientprintout`; RLS),
`alerts.0009`, `reminders.0003`, `media.0008` (choice lists only). New tables are empty. Run `scripts/verify_rls.py`
after the migrate (new checks: the five tables scoped 0 / own 1, the screening tables' UPDATE/DELETE refused even
through the bypass, their tenant move allowed).

- **Behaviour change for the live portal:** `PATCH /api/patients/{id}/pregnancies/{id}/` with a `status` other than
  `active` now ends the episode through `end_episode()` and **answers 409 `live_alerts`** (with `alert_ids`) while the
  pregnancy has a live alert -- the portal must show "resolve her alerts first". A hospital band on her is returned
  when the episode ends. The portal should move to `POST /api/pregnancies/{id}/discharge/` (it takes a reason and the
  follow-up text the discharge summary prints).
- **Check once after the deploy (read-only):** open alerts of pregnancies ended before this release no longer
  escalate (the sweep logs `N open alert(s) belong to ended pregnancies; not escalated`). In a Django shell on
  Railway: `Alert.objects.filter(status="open").exclude(pregnancy__status="active").count()` -- any found are shown
  in the portal's alert list for a clinician to resolve; nothing closes them automatically.
- **No new service, cron or periodic job.** The postnatal schedule, the screen reminder and the three new care
  activities are computed on read; printouts build inline without a broker (queue `default` with one); expired
  printout files go with the existing `cleanup_media`.
- **New switchable keys** (on after the deploy: no row = on): `mental_health_screening` and `printouts`; the locked
  key `postnatal_care` is listed and cannot be switched off. Her app shows her self-screening only once
  `mental_health_self_screening` is added to `DJANGO_MOMCARE_APP_FEATURES_ENABLED` -- do that only after the EPDS
  licence for commercial digital use is confirmed with the Royal College of Psychiatrists (design §9).
- **Alert emails:** a mental-health screening alert is High, so (with `DJANGO_MOMCARE_ALERT_EMAILS_ENABLED`) the
  care team is emailed as for any High alert -- the email names no patient and says only that a screening answer
  needs a call today. Her family is never emailed for it, whatever her consent.
- **What the portal will see on day one:** `epds_screen_due` counts every antenatal woman not yet screened (the
  honest state); pregnancies ended through the old PATCH before this release have no birth record, so they never
  appear postnatal.
- PDFs stay English (the Urdu spike's result is in the design doc); nothing to install.

### ANC schedule, reminders, tasks and handovers, alert response times (Phase 17)

**Migrations:** `reminders.0001–0002` (`reminders_clinicalreminderaction`, RLS on `organization_id`, and an
append-only trigger -- new function `momcare_refuse_change_except_tenant()` -- that refuses DELETE and any UPDATE
except of `organization_id`, the one change a patient transfer makes), `clinical_tasks.0001–0002` (tasks, shift
handovers and their items; RLS), `notifications.0010`, `reports.0003`, `transfers.0003` (choice lists only). All new
tables are empty; nothing is backfilled. The restricted role picks the tables up through its default privileges. Run
`scripts/verify_rls.py` after the migrate (new checks: the four tables scoped 0 / own 1, the reminder history's
UPDATE and DELETE refused even through the bypass, its tenant move allowed).

- **No new service, cron, variable or periodic job.** The schedule, the reminders, their care activities and the
  alert response report are computed on read (design X9); nothing needs a beat.
- **Every new feature is on after the deploy** (no switch row = on): `antenatal_visits` now also covers the WHO
  schedule, and two new switchable keys exist, `clinical_reminders` and `clinical_tasks`, for the platform admin to
  switch off per hospital if a hospital is not ready for them.
- **What the portal will see on day one:** `td_due` and `ifa_review_due` count every active pregnancy (nobody has
  recorded a tetanus dose or IFA counselling yet), and pregnancies past 24 weeks show their GDM screen overdue.
  That is the honest state of the record, not a fault; it clears as clinicians record what was done.
- **Staff need a branch for tasks and handovers**: a provider, nurse or care manager sees the tasks at the branches
  on their account (`User.locations`, required by the staff invite since Phase 1) plus what is assigned to them. An
  older account without a branch sees only its own; give it a branch in Staff if that is wrong.

### Feature switches, metering, antenatal visits (Phase 16)

**Migrations:** `organization.0043` (feature-switch columns on `organization_moduleregistry` and its first RLS
policy -- the table had none; it has no rows in production, nothing used it), `users.0011` (`users_authevent`,
platform-only RLS, UPDATE refused by trigger), `users.0012` (seeds the roles `ngo_field_worker` and
`family_member`; no feature uses them yet), `ai.0016` (`ai_aiusageevent`, RLS on `organization_id`),
`patients.0031` (nine nullable/defaulted columns on `patients_pregnancy`: the four new history answers default
`unknown`, a constant default, so no table rewrite), `visits.0001–0002` (`visits_clinicalvisit`, RLS). Run
`scripts/verify_rls.py` after the migrate (new checks: the three tenant tables, the platform-only `users_authevent`
and its append-only trigger, the NULL-hospital AI usage row).

- **Every feature stays on after the deploy**: a hospital with no switch row has every feature (the live portal
  keeps working). Only the platform admin switches (`/api/platform-admin/hospitals/{id}/features/{key}/`, audited);
  safety features cannot be switched off.
- **AI usage** is recorded for every OpenRouter call from this deploy on (tokens, latency, and the cost OpenRouter
  reports -- requests now ask for `usage: {include: true}`). Never the prompt or the answer. **Verify once on
  Railway** (the build sandbox could not reach openrouter.ai): after a real summary or care plan, a row in
  `ai_aiusageevent` should carry a non-null `cost`; a null cost means OpenRouter did not report one and the
  Phase 23 dashboard will show cost as unknown (it is never estimated).
- **Sign-in events** are recorded from this deploy on (never the email address: an HMAC with `DJANGO_SECRET_KEY`,
  so **rotating the secret key changes the hashes** -- old and new events of one address no longer match; never the
  full IP: a /24 or /48 prefix, through `DJANGO_NUM_PROXIES`).
- **Prune (new periodic job):** beat runs `users.prune_auth_events` daily, at 21:30 UTC (the `beat` service picks it up from the
  code; nothing to add). Where there is no beat, a daily cron service `python manage.py prune_auth_events`
  (variables as references to `web` like the other crons) does the same.
- **PDF font:** report PDFs now embed DejaVu Sans (in the repository, `core/common/fonts/`, Bitstream Vera licence);
  nothing to install. Urdu is still not shaped in PDFs.
- No new service and no new required variable.

### Scale and operations (Phase 13)

**Migrations** `monitoring.0023–0025` and `alerts.0006–0008` add a database-derived `organization_id` to readings,
risk assessments, alerts and alert events (trigger-filled, backfilled in 5,000-row batches, NOT NULL via a
validated check, indexes built `CONCURRENTLY`) and switch those four RLS policies to it. `monitoring.0024` and
`alerts.0007` are **non-atomic** on purpose. If the release is interrupted during `CREATE INDEX CONCURRENTLY`, an
INVALID index can be left behind: drop it as the owner (`DROP INDEX CONCURRENTLY reading_org_recorded;` -- or
`assessment_org_assessed`, `alert_org_status_raised`, `alertevent_org_created`) and redeploy; every step re-runs
safely. On the live demo data the whole migrate takes seconds (locally ≈ 9 s for 84,000 readings and as many
assessments). Afterwards run `scripts/verify_rls.py` (six new checks). Also `privacy.0001–0002` (her data export,
account closures; RLS), `media.0006`, `notifications.0009` (an operations email has no hospital).

**Every connection now runs with `jit=off`** (`DATABASES OPTIONS`, a libpq startup parameter); nothing to set on
Railway's Postgres. Behind a connection pooler that refuses startup parameters (PgBouncer, Neon's pooled URL) set
`DJANGO_DB_JIT_OFF=false` and run `ALTER DATABASE … SET jit = off` as the owner instead.

**New cron service (recommended):** `check-heartbeats`, start command `python manage.py check_heartbeats`, schedule
`*/15 * * * *`, variables as references to `web` like the other crons (`DATABASE_URL=${{web.DATABASE_URL}}`,
`DJANGO_MOMCARE_OPS_ALERT_EMAIL=${{web.DJANGO_MOMCARE_OPS_ALERT_EMAIL}}`, …), plus `DJANGO_MOMCARE_OPS_ALERT_EMAIL`
on `web` itself. It exits 1 while escalation is stale (the cron's run shows red) and emails once an hour at most.
With beat running, `common.check_heartbeats` does the same every 5 minutes and the cron can go. Optional daily cron
`python manage.py prune_notifications` (beat: `notifications.prune`, daily at 21:20 UTC).

**Uptime monitor (outside Railway; the only thing that notices if *everything* stops):** a free UptimeRobot or Better
Stack HTTP monitor on `https://api.momcare.solutions/health/` every 5 minutes, alerting the same address when the
status is not 200 **or** the body lacks the keyword `"escalation": {"state": "ok"` (both services support a keyword
check). That covers web down, database down and the escalation cron stopping, even if `check-heartbeats` stopped
too.

**Slow queries in Postgres:** as the owner role (`MIGRATION_DATABASE_URL`), `ALTER DATABASE railway SET
log_min_duration_statement = '500ms';` and `ALTER DATABASE railway SET log_parameter_max_length = 0;` (database name
as in the URL; new connections pick it up). Statements slower than 500 ms then appear in the Postgres service's logs
**without their parameter values** (values can be patient data). Django's own slow-request line is on by default.

**Data rights:** no service. Her export is built inline without a broker (task `privacy.build_data_export` on
`default` with one) and stored like report exports (expires through `cleanup_media`).

### Backups and the restore drill (Phase 13)

Railway's Postgres volume can be backed up from the dashboard where the plan offers it, but a backup is only as
good as its last restore. The drill, also run locally on 2 Dec 2026 (timings in the Phase 13 design doc: dump
1.2 s, restore 4.7 s, verify 4 s on a 142 MB database):

1. **Dump as the owner role** (`postgres` on Railway, which bypasses RLS; every tenant table has FORCE ROW LEVEL
   SECURITY, and pg_dump runs with `row_security = off`, so a role that RLS binds -- `momcare_app` -- fails with an
   error instead of dumping anything):
   `pg_dump --format=custom --no-owner --no-privileges "$MIGRATION_DATABASE_URL" -f momcare-$(date +%F).dump`
   (from a machine with `pg_dump` 16; Railway's TCP proxy URL works from outside). Store it outside Railway, private
   (the file holds every patient's data: encrypt it, e.g. `gpg -c`, and keep it out of git and shared drives).
2. **Restore to a scratch database**, never over production: `createdb momcare_restore` (locally, or a throwaway
   Railway Postgres) and `pg_restore --no-owner --no-privileges --exit-on-error -d postgres://…/momcare_restore
   momcare-….dump`. Table data loads in foreign-key order, so the derive triggers find each row's pregnancy.
3. **Check it:** row counts of `monitoring_vitalreading`, `patients_patient`, `users_user`, `organization_auditlog`
   equal the source's; `SELECT count(*) FROM pg_policies` and `… FROM pg_class WHERE relrowsecurity AND
   relforcerowsecurity` equal the source's; `DATABASE_URL=postgres://…/momcare_restore uv run python manage.py
   migrate --check`; `DATABASE_URL=postgres://…/momcare_restore uv run python scripts/verify_rls.py` (all checks pass).
4. **Write down** the date, the dump size, and how long dump and restore took; drop the scratch database
   (`dropdb momcare_restore`) and delete any unencrypted copy.

Run the drill at least monthly and before any risky migration. A `--no-owner --no-privileges` restore leaves the
tables owned by whoever restored them and grants nothing to `momcare_app`: to promote a restore to production,
re-create the role's grants as in "Database roles" first.

### Appointment reminders and the missed-medicines check (Phase 8)

`python manage.py send_appointment_reminders` reminds her (in-app, plus an email through the alert-email
outbox, so it is sent only when `DJANGO_MOMCARE_ALERT_EMAILS_ENABLED` is on and goes to the test inbox outside
production) and the staff member (in-app) once, in the 24 hours before each booked appointment.
`python manage.py check_medication_adherence` opens a "medicines missed 3 days in a row" flag (one
notification each to the care team and to her). Beat runs them as `appointments.send_reminders` (every
15 minutes) and `adherence.sweep_missed_medication` (hourly) once the `beat` service exists; until then each
needs a Railway cron service like the others (`*/15 * * * *` and `7 * * * *`), but only once real
appointments or medicine schedules exist. Both are idempotent and run under `bypass_rls()`.

### One service for both AI sweeps (`run_ai_sweeps`)

`python manage.py run_ai_sweeps` runs the care plan sweep, then the AI summary refresh. If one raises, the
other still runs, and the command then exits with an error so the cron run shows as failed. Both are
idempotent, so running them every 15 minutes is cheap: a summary is rewritten only when it is missing or
older than `MOMCARE_AI_SUMMARY_REFRESH_HOURS` (default 4), so each one is still rewritten about every 4 hours
and OpenRouter cost does not change. On Railway, in the `ai-summary-sweep` service: **Settings → Deploy →
Custom Start Command** `python manage.py run_ai_sweeps` and **Cron Schedule** `*/15 * * * *`. The two
separate commands remain available.

### Plans are written by a Celery worker (`care_plans.process_assessment`)

Writing a plan means two live web searches and takes 10-20 seconds. With a broker the reading is
saved, the request returns, and the `care_plans.process_assessment` job (`ai` queue) writes the plan
and any reading advice afterwards; the app shows "your plan is being prepared" until it is there.
Without a broker it is written inside the request, as today. The old
`CARE_PLAN_GENERATE_IN_BACKGROUND` variable is gone: Phase 2 put every job behind one switch
(`REDIS_URL` + `DJANGO_BACKGROUND_JOBS`). Setup is in "Background jobs" below.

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

## Background jobs: Redis, worker and beat (Phase 2)

**Nothing here is needed for the app to work.** Without `REDIS_URL` every job runs inline in `web`
(exactly as before Phase 2) and the crons keep running the schedules. With it:

| Queue | Jobs |
|---|---|
| `default` | `alerts.escalate_due_alerts` (beat, every minute), `common.heartbeat` (beat, every minute), `common.flush_expired_tokens` (beat, daily at 21:10 UTC), `monitoring.check_device_offline` (beat, every 15 min, Phase 5), `appointments.send_reminders` (beat, every 15 min, Phase 8), `adherence.sweep_missed_medication` (beat, hourly, Phase 8), `bands.generate_ngo_tasks` (beat, every 15 min, Phase 10A; Phase 22 adds low stock and expiring certificates), `emergencies.prune_ambulance_positions` (beat, daily at 21:40 UTC, Phase 22) |
| `ai` | `ai.generate_summary` (debounced, coalesced per patient), `care_plans.process_assessment` (plan + reading advice per reading), `care_plans.run_ai_sweeps` (beat, every 15 min = the `run_ai_sweeps` command) |
| `email` | `email.send` (OTP, password reset, staff invite/resend, hospital application emails), retried 4x with back-off |

The four daily jobs run at a clock time, not every 24 hours: `common.flush_expired_tokens` 21:10 UTC,
`notifications.prune` 21:20, `users.prune_auth_events` 21:30, `emergencies.prune_ambulance_positions` 21:40
(02:10 to 02:40 in Pakistan). Beat's schedule file is lost on every deploy, and an interval then restarts from beat's
start, so a 24-hour interval never came due while beat was deployed more often than once a day. A clock time is
missed only when no beat that started before that minute is running at it (a deploy across it); the job then runs the
next night. Two beats alive across a clock time send that job twice, which is harmless: each job deletes by a cut-off.

Jobs are sent only after the request's transaction commits; if Redis refuses one at that moment
the job runs inline instead (logged), so a Redis outage slows requests but loses nothing. The
broker uses the URL's database (db 0 for Railway's URL) and the cache (throttles, heartbeats) the
next one (db 1), so a cache clear can never flush queued jobs. Task results are not stored.

### Railway steps (dashboard, project `momcare`, environment `production`)

1. **Add Redis.** **New** → **Database** → **Add Redis**. Leave its name `Redis` (the references
   below use it).
2. **New service `worker`**: **New** → **GitHub Repo** → `MomCare-AI/momcare-backend`, rename it
   `worker`.
   - **Variables → Raw Editor**: one line per variable `web` has, each a reference to `web`, plus
     Redis:
     ```
     DJANGO_SETTINGS_MODULE=${{web.DJANGO_SETTINGS_MODULE}}
     DJANGO_SECRET_KEY=${{web.DJANGO_SECRET_KEY}}
     DJANGO_ALLOWED_HOSTS=${{web.DJANGO_ALLOWED_HOSTS}}
     DJANGO_ADMIN_URL=${{web.DJANGO_ADMIN_URL}}
     DATABASE_URL=${{web.DATABASE_URL}}
     DJANGO_OPENROUTER_API_KEY=${{web.DJANGO_OPENROUTER_API_KEY}}
     DJANGO_EMAIL_BACKEND=${{web.DJANGO_EMAIL_BACKEND}}
     DJANGO_EMAIL_HOST_USER=${{web.DJANGO_EMAIL_HOST_USER}}
     DJANGO_EMAIL_HOST_PASSWORD=${{web.DJANGO_EMAIL_HOST_PASSWORD}}
     DJANGO_DEFAULT_FROM_EMAIL=${{web.DJANGO_DEFAULT_FROM_EMAIL}}
     DJANGO_FRONTEND_URL=${{web.DJANGO_FRONTEND_URL}}
     DJANGO_SUPPORT_EMAIL=${{web.DJANGO_SUPPORT_EMAIL}}
     REDIS_URL=${{Redis.REDIS_URL}}
     ```
     (and any other `DJANGO_*` `web` has -- every email-related one matters, the worker sends the
     mail now). `DATABASE_URL` must be `web`'s restricted `momcare_app` role, **never**
     `${{Postgres.DATABASE_URL}}`; do **not** add `MIGRATION_DATABASE_URL`.
   - **Settings → Deploy → Custom Start Command**:
     `celery -A config.celery_app worker -Q default,ai,email -l info --concurrency 1` (was 2 until 15 Dec 2026: one process is plenty at this traffic and saves ~100 MB)
   - No cron schedule, no public domain.
3. **New service `beat`**: same repository, rename it `beat`, the **same variables** as `worker`.
   - **Custom Start Command**: `celery -A config.celery_app beat -l info`
   - Exactly **one** beat instance, ever (two would send every schedule twice; escalation would stay
     correct -- it is idempotent -- but AI sweeps would double).
   - **`worker`, `beat` and `ocr-worker` must deploy every push to `main`, like `web`**: Settings → Source →
     connected repository, branch `main`, automatic deploys on. A service created through the API with a project
     token gets **no** GitHub trigger (the token cannot create one), so it keeps running the commit it was first
     deployed at. That happened here: until 4 Dec 2026 the three ran a pre-Phase-16 commit while `web` ran Phase 23,
     so the worker did not know the Phase 16–23 tasks. Check after each merge: the latest deployment of each of the
     four services names the same commit as `main`.
4. **`web` → Variables**: add `REDIS_URL=${{Redis.REDIS_URL}}`. Redeploy `web` last; it starts
   queueing from this deploy. (Deploying `web` with `REDIS_URL` before the worker runs is safe but
   pointless: jobs wait in Redis until a worker takes them.)
5. **Verify** (`GET https://api.momcare.solutions/health/`, a few minutes later):
   `"redis": "ok"`, `"background_jobs": "queued"`, `worker.state` `"ok"` with `age_seconds` < 90,
   `escalation.state` `"ok"`. Then invite a staff member to a real address: the response says
   `"email_status": "queued"` and the email arrives; the `worker` log shows
   `Task email.send[...] received`.
6. **Retire the crons, one at a time, only after step 5 passes:**
   - `escalate-alerts`: pause it (Settings → Cron Schedule removed, or delete the service), wait
     five minutes, and confirm `/health/` still shows `escalation.age_seconds` under ~90 (beat is
     now the only clock). Then delete the service. If the age climbs past 120, beat is not running:
     restore the cron first, then debug.
   - `ai-sweeps` (`run_ai_sweeps`): beat runs the same command as `care_plans.run_ai_sweeps` every
     15 minutes; delete the cron once the worker log shows that task received. Running both at once
     is harmless (each sweep skips finished work) but doubles the checks.
7. **Optional: the connection pool.** On `web` (and `worker`), `DJANGO_DB_POOL=true`. Check
   Postgres' `max_connections` against processes x `DJANGO_DB_POOL_MAX_SIZE` first.

To go back to inline at any time: `DJANGO_BACKGROUND_JOBS=false` on `web` (keeps Redis for the
cache and health), or remove `REDIS_URL`. Then restore the crons before stopping beat.

---

## Documents and OCR (Phase 6)

**Nothing here is needed for the app to boot.** Without a bucket, documents are stored in Postgres
(`DJANGO_MOMCARE_MEDIA_STORAGE` defaults to `database` in production when `DJANGO_STORAGE_*` is not set:
they survive redeploys and the OCR worker can read them; fine at demo scale, not for thousands of scans).
Without the OCR worker, every extraction job ends `failed` with `error_code: ocr_unavailable` and a
sentence for the user -- the forms still work by hand, and no fake values are ever produced in production.

### A private bucket (recommended before real uploads)

Oracle Object Storage (S3-compatible, already supported) or any S3 bucket, **private** (no public read,
no public listing): documents are streamed through Django after a signed-link check, never served from
the bucket's own URL. On `web` **and** `ocr-worker` set:

```
DJANGO_STORAGE_ACCESS_KEY_ID=...
DJANGO_STORAGE_SECRET_ACCESS_KEY=...
DJANGO_STORAGE_BUCKET_NAME=momcare-documents
DJANGO_STORAGE_ENDPOINT_URL=https://<namespace>.compat.objectstorage.<region>.oraclecloud.com
DJANGO_STORAGE_REGION_NAME=<region>
```

Documents already stored in Postgres stay there and keep working only while
`DJANGO_MOMCARE_MEDIA_STORAGE=database`; switching to the bucket applies to new uploads -- move old ones
before switching (not scripted yet), or set the variable explicitly to keep `database`.

### The `ocr-worker` service (needs Redis and the Phase 2 `worker` first)

EasyOCR holds ~1.4 GB of RAM per process and takes 1-3 s per page warm (2-7 s for the first job after a
start), so it runs as its own service on its own queue, `ocr`, with **one** process.

1. **New** → **GitHub Repo** → `MomCare-AI/momcare-backend`, rename it `ocr-worker`.
2. **Variables → Raw Editor**: the same references to `web` as the `worker` service (see "Background
   jobs": `DJANGO_SETTINGS_MODULE`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_ADMIN_URL`,
   `DATABASE_URL=${{web.DATABASE_URL}}` -- the restricted role -- and `REDIS_URL=${{Redis.REDIS_URL}}`),
   the `DJANGO_STORAGE_*` references if a bucket is set, plus:
   ```
   DJANGO_MOMCARE_OCR_ENGINE=easyocr
   DJANGO_MOMCARE_OCR_MODEL_DIR=/app/.easyocr
   ```
3. **Settings → Build → Custom Build Command** (installs the optional `ocr` group and bakes the model
   weights into the image, so the worker never downloads from GitHub at runtime):
   ```
   uv sync --locked --no-dev --group ocr && uv run python manage.py ocr_check --download
   ```
   The `ocr` group installs torch from PyPI, which bundles CUDA libraries (~5.6 GB installed; it runs on
   CPU). A CPU-only torch is much smaller (`uv pip install --reinstall --index-url
   https://download.pytorch.org/whl/cpu torch torchvision` after the sync) -- **not verified**: that index was
   unreachable from the build sandbox, so check that cp314 CPU wheels exist for the pinned torch first.
4. **Settings → Deploy → Custom Start Command**:
   `celery -A config.celery_app worker -Q ocr -l info --concurrency 1 --max-tasks-per-child 1` (since 15 Dec 2026: the ~700 MB EasyOCR model is freed after each report instead of being held for days; each report reads ~10-20 s slower)
   (never add `ocr` to the main `worker`'s `-Q`: that process does not have easyocr installed.)
5. **Memory: at least 2 GB** (measured peak ~1.35 GB for the process with English weights). No public
   domain, no cron.
6. **Verify**: the deploy log of the build shows `engine=easyocr ... segments=4`; then in the portal (or
   Postman → Document Extraction) upload an ID card: the job goes `queued` → `ready` within ~10 s, and
   `engine` is `easyocr`. The `ocr-worker` log shows `Task ocr.run_extraction[...] received`.

The hourly cleanup (`media.cleanup`: unsaved uploads past 24 h, deleted documents' bytes past 30 days)
runs from `beat` on the default queue. Without beat, run `python manage.py cleanup_media` as a cron.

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
