# Phase 2: Background jobs and request-path cleanup

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-2-background-jobs` (stacked on Phases 0–1)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 2". Plan: this document.

## Goal

No slow work inside web requests, and the system able to scale horizontally — **without** requiring
anything on Railway today. Production has no Redis and no worker (verified 1 Dec), so every change works
in two modes:

- **No broker** (`REDIS_URL` unset, or `memory://` locally/CI/tests): every job runs inline, exactly as
  before this phase. This is what production runs until the user adds Redis.
- **Broker** (`REDIS_URL=redis://…`): jobs go to Celery queues `default`, `ai`, `email`; beat runs the
  schedules.

## What was built

### 1. One dispatch seam — `core/common/tasks.py::enqueue()`
`enqueue(task, *args, inline=None, countdown=None, on_commit=True)` returns `"queued"` or `"inline"`.
No broker → runs `inline()` (or `task(*args)`) now, in the caller's transaction and RLS tenant. Broker →
`task.apply_async()` inside `transaction.on_commit`, so a worker never sees an uncommitted or rolled-back
row. If the broker refuses at that moment, the **worker form** (`task(*args)`, which loads rows by id under
`bypass_rls()`) runs right there — the inline form cannot, because the request's `SET LOCAL` tenant is gone
after commit. One setting decides: `BACKGROUND_JOBS_ENABLED = REDIS_CONFIGURED and DJANGO_BACKGROUND_JOBS`.

Queue routing (`CELERY_TASK_ROUTES`): `ai.*` and `care_plans.*` → `ai`; `email.*` → `email`; everything else
→ `default`. Acks late + reject-on-worker-lost + prefetch 1 (every task is idempotent), results ignored.

`config/__init__.py` now loads the Celery app. **Found by the real-Redis run:** without it a web process
never imported `config.celery_app`, `@shared_task`s bound to Celery's default app (AMQP on localhost) and
every queued job silently fell back to inline (the fallback logged it, which is how it was seen).

### 2. Out of the request path (with a broker)
| Work | Task | Queue | Notes |
|---|---|---|---|
| AI summary (reading, onboarding, deactivation) | `ai.generate_summary` | ai | debounced + coalesced, see below |
| Care plan + reading advice | `care_plans.process_assessment` | ai | existing task, now via `enqueue` |
| Every email (OTP, reset, invite, resend, hospital application received/approved/rejected) | `email.send` | email | rendered in the request, delivered by the worker, 4 retries with back-off |

Scoring, the `RiskAssessment` and the alert stay **synchronous** in the reading's transaction (the
"scoring and alerting are one transaction" rule is untouched). Note-enhance and the platform-admin template
review stay synchronous: the user is waiting for that answer on screen.

### 3. Beat schedule (`CELERY_BEAT_SCHEDULE`, in code; file scheduler)
| Entry | Task | Every |
|---|---|---|
| escalate-alerts | `alerts.escalate_due_alerts` (now under `bypass_rls()`, writes the escalation heartbeat) | 60 s |
| worker-heartbeat | `common.heartbeat` | 60 s |
| ai-sweeps | `care_plans.run_ai_sweeps` → `call_command("run_ai_sweeps")`, one at a time (cache lock), 14/15 min limits | 15 min |
| flush-expired-tokens | `common.flush_expired_tokens` → simplejwt `flushexpiredtokens` | daily |

The cron commands are unchanged and still work (`escalate_alerts` also writes the heartbeat now).

### 4. Signals fire on create only
The `RiskAssessment` `post_save` receivers in `core/ai/signals.py` and `care_plans/signals.py` ignored
`created`, so every risk review (`review_status`, `confirmed_risk_level` saves) re-ran the AI summary and
the care plan. Both now return on `created=False`. The `VitalReading` receivers already checked it.

### 5. Database and cache
- `CONN_HEALTH_CHECKS = True` in production.
- `DJANGO_DB_POOL=true` turns on Django's psycopg pool (`psycopg[pool]` added) and forces `CONN_MAX_AGE=0`.
  Verified locally against Postgres under production settings (`ConnectionPool`, max 4, query ran).
- Cache: Redis (`django.core.cache.backends.redis.RedisCache`, broker db + 1) when `REDIS_URL` is real,
  else the database cache as before; local stays locmem.
- `pg_trgm` + GIN trigram index `patient_search_trgm` over `UPPER(first_name)`, `UPPER(last_name)`,
  `UPPER(first || ' ' || last)`, `UPPER(phone)`, `UPPER(national_id)`, `UPPER(mrn)` — the exact expressions
  Django's `icontains` produces (`patients/0024`, with `TrigramExtension()`).

### 6. Query fixes
- **Alerts list**: sorted with a SQL `CASE` severity rank + `raised_at` + `id` and paginated in the database
  (was `sorted(queryset)` in Python — every alert ever raised, per page view). `unacknowledged` is a `COUNT`.
- **Worklist**: the three gap conditions are SQL `CASE` flags summed into `_gap_count`, filtered `> 0`,
  ordered `-_gap_count, created_at, id`, paginated in the database; only the page's rows get their
  human-readable reasons in Python (same `_reasons_for`).
- **Unpaginated lists**: clinical tags, note templates and status labels returned every row; now
  `CataloguePagination` (standard envelope, 200 per page, max 500).
- **N+1 tests**: `test_phase2_query_counts.py` compares SELECT counts for the same request at 2 and 6 rows on
  patients, alerts, staff, worklist, locations, patient requests and readings — all flat. (Care plans: see
  Deferred.)

### 7. `/health/`
Adds `redis` (`ok`/`down`/`not configured`, 1 s ping), `worker` and `escalation`
(`{state: ok|stale|never|not configured, last_seen_at, age_seconds}`, from heartbeats in the shared cache),
`background_jobs` (`queued`/`inline`). Only the database decides readiness (503); everything else is
reported, never fatal.

### 8. Ops hardening requested mid-phase
- **`DJANGO_NUM_PROXIES` defaults to 1 in production** (base/local stay `None`).
- **`gunicorn.conf.py`** at the repo root carries every gunicorn option (bind `0.0.0.0:$PORT`, 2 workers,
  60 s timeout, logs to stdout, path-only access log `%(U)s`). The Procfile line is now
  `gunicorn config.wsgi:application`. Verified: `gunicorn config.wsgi:application --print-config` with
  `PORT=8123` shows `bind = ['0.0.0.0:8123']`, `workers = 2`, `timeout = 60`, `accesslog = -`,
  `errorlog = -`, `access_log_format = %(h)s %(t)s "%(m)s %(U)s" %(s)s %(b)s %(M)sms`; `--check-config` passes.

## Data model
No clinical data. One migration: `patients/0024_patient_search_trigram_index` (pg_trgm extension + GIN index).
No new tenant tables, so no RLS migration and no `verify_rls.py` change.

## Endpoints
No new endpoints, no removed fields. Additive: `email_status` on `POST /api/staff/` and
`POST /api/staff/{id}/resend-invite/`; pagination keys on the three catalogue lists; more keys on `/health/`.
Postman (both collections): every affected request's description says what is now asynchronous; new
`Health → Get Health` request in both (identical).

## Builder's calls
1. **Broker detection**: only `redis://`/`rediss://` counts; `memory://` and unset mean inline. The old
   default `redis://redis:6379/0` (a docker-compose host never run here) is gone — it made a missing variable
   look like a broker. `DJANGO_BACKGROUND_JOBS=false` is a kill switch; it cannot turn jobs on without Redis.
2. **Debounce rule**: a new reading regenerates the AI summary only if (a) there is no summary, (b) the
   reading's **final** risk level differs from `risk_level_at_generation`, or (c) the summary is older than
   `MOMCARE_AI_SUMMARY_READING_REFRESH_HOURS` (24). This applies in **both** modes (it saves a paid AI call
   per reading in production today too) and deliberately re-narrows the 27 Sep "every reading" rule, as the
   roadmap asks; staleness stays bounded by the 4-hourly refresh sweep. **Coalescing** (broker only): a cache
   key per patient (`cache.add`, taken on commit) lets one job be pending; it waits
   `MOMCARE_AI_SUMMARY_COALESCE_SECONDS` (60) and reads her latest data when it runs, so a burst of readings
   costs one call. The worker clears the key first, so a reading during the call queues a fresh job. The
   deactivation summary is never coalesced, and a pending reading job skips an inactive patient so it cannot
   unfreeze her summary.
3. **`email_sent` semantics**: every mail function returns `EmailOutcome` (`sent`/`queued`/`failed`), truthy
   unless `failed`. `email_sent` stays a boolean meaning "left the request successfully" (true for sent and
   queued); the new `email_status` says which. "Queued" is not "delivered": a worker failure after 4 retries is
   in the worker log only. The message is rendered in the request and only the rendered text goes to Redis
   (an OTP code cannot be re-derived later); results are not stored, so it does not stay there. A side effect:
   forgot-password timing no longer depends on the mail server.
4. **What moved to which queue**: as the table in §2/§3. Escalation on `default` so an AI backlog can never
   delay the clinical clock or a sign-in code.
5. **Pool settings**: opt-in (`DJANGO_DB_POOL`), min 1 / max 4 / timeout 10 s per process, `CONN_MAX_AGE`
   forced to 0 (Django refuses both). Off by default because Railway's Postgres connection limit has not been
   checked and 2 web workers + 2 Celery children could hold 16 connections. `CONN_HEALTH_CHECKS` always on.
6. **Beat scheduler**: `celery.beat:PersistentScheduler` with the schedule in settings, replacing the unused
   `django_celery_beat` `DatabaseScheduler`: one reviewed source, no admin edits, no table grants for the
   restricted role. A lost schedule file after a redeploy only restarts the intervals. Exactly one beat
   service.
7. **Broker/cache databases**: broker on the URL's own db (0 on Railway), cache on the next one, so
   `cache.clear()` (FLUSHDB) can never drop queued jobs.
8. **Heartbeats in the cache**, not a table: production's cache is shared (Redis or DB), no migration, and a
   cleared cache honestly reads as "never" for a minute. Worker stale after 3 min, escalation after 10 min
   (two Railway cron intervals).
9. **Catalogue pagination** at 200/page (not 25): the portal loads these whole into pickers; the envelope
   keeps `count`/`results` where they were.
10. **Worklist tie order** is now `created_at, id` inside a gap count (it was whatever order Postgres
    returned) — stable across pages.
11. **`DJANGO_NUM_PROXIES` default 1 in production** (coordinator request): Railway has exactly one edge proxy;
    `None` let a forged `X-Forwarded-For` mint a fresh throttle bucket per request. Implemented as a copy of
    `REST_FRAMEWORK` so importing production settings can never mutate base's dict. Tested in a clean
    subprocess (settings resolve once at import, and the test process already imported base with `.env`).
12. **Gunicorn options in `gunicorn.conf.py`** (coordinator request): any start command — Procfile or a
    dashboard override — gets the PHI-safe path-only access log. `WEB_CONCURRENCY`/`GUNICORN_TIMEOUT` can
    tune workers/timeout without editing the file.
13. **Care plan setting removed**: `CARE_PLAN_GENERATE_IN_BACKGROUND` is folded into the single switch.

## Deferred / not built in this phase
- **Railway itself** (Redis, `worker`, `beat`, deleting the crons): needs the dashboard; exact steps are in
  `DEPLOY.md` → "Background jobs". Until then production runs inline exactly as before.
- **Care-plan list N+1**: `GET /api/care-plans/` embeds the whole layered plan per row (~12 queries per plan,
  bounded by the page size). A flat version needs a prefetch-aware rewrite of `layered_section()`; left out of
  the query-count test with a comment.
- **Per-patient fan-out of the summary sweep**: `run_ai_sweeps` still refreshes patients one after another in
  one task (15-minute limit). Fanning out to `ai.generate_summary` per patient is the next step when patient
  counts grow.
- **Email delivery status after queueing** (delivered/bounced) is not tracked; Phase 7 (notifications) owns
  delivery records.
- **Reading POST p95 < 300 ms with real AI inline**: only true with a broker. Without one, a reading that
  starts a care plan still waits on the AI (10–20 s), as before.

## Verification

### Reading POST latency (local)
Django test client, 50 measured POSTs after 5 warm-up (`core/common/tests/latency_probe.py`, run explicitly):

| Mode | median | p95 | max |
|---|---|---|---|
| Inline, AI provider mocked to answer instantly | 59.5 ms | 72.6 ms | 74.7 ms |
| Queued to a **real local Redis** (56 jobs landed on `ai`: 55 care plan + 1 coalesced summary) | 36.9 ms | 42.7 ms | 45.2 ms |

The inline figure understates real inline cost: with a live key, a reading that starts a plan waits 10–20 s.

### Load-test baseline (Locust)
`loadtests/locustfile.py`, `uvx locust` 2.47.0, gunicorn (2 workers, `gunicorn.conf.py`) on local settings,
local Postgres, no OpenRouter key (AI calls fail fast), 10 users, spawn 5/s, 45 s, one hospital with 20
patients. Percentiles in ms:

| Endpoint | Inline: p50 / p95 / p99 | Queued (Redis + worker): p50 / p95 / p99 |
|---|---|---|
| POST readings | 110 / 230 / 1400 | 77 / 140 / 1100 |
| GET patients | 58 / 84 / 500 | 58 / 100 / 250 |
| GET alerts | 49 / 160 / 410 | 47 / 81 / 230 |
| GET readings | 42 / 190 / 500 | 40 / 57 / 370 |
| Aggregate | 73 / 340 / 780 (7.5 req/s, 0 failures) | 61 / 200 / 1000 (7.6 req/s, 0 failures) |

The worker drained the `ai` queue during the run (length 0 at the end). p99 outliers coincide with the
first requests of each user (logins take ~0.5–1 s: PBKDF2 password hashing, by design).

### Real broker path
Worker (`-Q default,ai,email --concurrency 2`) and beat against local Redis: a queued email, heartbeat and
summary were received by the worker (the email printed by the console backend); beat sent
`alerts.escalate_due_alerts` and `common.heartbeat` on its own; `celery inspect stats` reported
`{"alerts.escalate_due_alerts": 1, "common.heartbeat": 1}` completed. `/health/` under gunicorn with Redis:
`"redis": "ok", "background_jobs": "queued"`. Opt-in test `test_a_job_really_lands_on_its_redis_queue`
(`MOMCARE_TEST_REDIS_URL=redis://localhost:6379/15`) passes. The trigram index: `EXPLAIN` (seqscan off) shows
`Bitmap Index Scan on patient_search_trgm` for the first-name, last-name, full-name and phone branches.

### Fault injection (each test failed with the protection removed, passed restored)
1. AI signal `if not created` removed → `test_reviewing_an_assessment_does_not_regenerate_the_summary` failed.
2. Care-plan signal `if not created` removed → `test_a_risk_review_save_does_not_rerun_the_care_plan` failed.
3. Alerts back to an in-Python sort → `test_alert_list_does_not_load_every_alert_to_render_a_page` failed.
4. `bypass_rls()` removed from the escalation task → `test_the_escalation_task_runs_under_the_rls_bypass` failed.
5. Production `NUM_PROXIES` default back to `None` → `test_num_proxies_defaults_to_one_behind_railway` failed.
6. `enqueue` sending before commit → `test_with_a_broker_the_job_is_sent_only_after_the_commit` failed.
7. Coalescing key ignored → `test_a_burst_of_readings_queues_one_summary_job_per_patient` failed.
8. `enqueue` forced inline → `test_no_openrouter_call_happens_inside_the_reading_post` failed.

### Suite and checks
- `uv run pytest -q -p no:cacheprovider` → `1851 passed, 5 skipped` (full suite, real Postgres; also run
  with `--create-db` after the migration). The 5th skip is the opt-in real-Redis test.
- `uv run ruff check .` → `All checks passed!`; changed files formatted with `ruff format`.
- `uv run mypy momcare_platform` → `Success: no issues found in 448 source files`.
- `uv run lint-imports` → `Contracts: 2 kept, 0 broken.`
- `uv run python manage.py makemigrations --check --dry-run` → `No changes detected`.
- Served for real: gunicorn (via `gunicorn.conf.py`) with and without Redis, `/health/` read in both modes,
  readings/patients/alerts exercised by the Locust run above.
