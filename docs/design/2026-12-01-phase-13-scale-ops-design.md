# Phase 13: Scale and operations

**Date:** 2026-12-02 · **Status:** In review · **Branch:** `feat/phase-13-scale-ops` (stacked on Phases 0–12)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 13" (decision D26: the live system is demos and
testing only). Plan: this document.

## Goal

Make the platform ready to grow and to be run: the hot tables' RLS stops joining three or four tables per row,
the time-series volume has a tested partitioning plan, load is measured instead of guessed, failures reach a
person, the API is versioned and documented, a patient can take her data and close her account, and a backup is
something that has actually been restored.

## What was built

### 1. Hot-table RLS: a database-derived `organization_id`

`monitoring_vitalreading`, `monitoring_riskassessment`, `alerts_alert` and `alerts_alertevent` had policies that
joined pregnancy → patient → location (and alert for events) for **every row** a query touched, with each joined
table running its own policy inside the subquery. They now carry `organization_id` and their policy compares it
directly:

```sql
organization_id = (SELECT NULLIF(current_setting('app.current_org_id', true), '')::uuid)
OR (SELECT current_setting('app.rls_bypass', true)) = 'on'
```

Still fail closed (unset variable → NULL → no row; an NGO session sets only its own variable → no row). The
scalar subqueries make Postgres read each setting once per statement (an InitPlan) instead of once per row.

**The copy cannot drift**, which is what makes the direct policy as strict as the join it replaced:

- `BEFORE INSERT OR UPDATE` trigger `derive_organization` on each table **always overwrites** the column from the
  row's own chain (`momcare_derive_org_from_pregnancy()`; events copy their alert's column,
  `momcare_derive_org_from_alert()`), whatever the application sent — bulk_create, `queryset.update()`, raw SQL or
  a stale instance saved after a transfer all end up right. It runs as the caller (SECURITY INVOKER), under the
  caller's RLS: a session that cannot see the pregnancy derives NULL and the write is refused by the policy check
  (and NOT NULL) — fail closed, as the old WITH CHECK was. Tested: hospital B inserting a reading for hospital A's
  pregnancy with `organization_id = B` is refused inside Postgres.
- `AFTER UPDATE OF location_id ON patients_patient` (only when the new branch is in another hospital) and
  `AFTER UPDATE OF patient_id ON patients_pregnancy` cascade: they re-write the four tables' column for her
  pregnancies (`momcare_cascade_tenant_columns`). The old policy followed her current location by itself; a stored
  copy would otherwise leave her readings readable by the hospital she left.
- `DerivedTenantForeignKey` (`core/common/fields.py`): `db_returning = True`, so Django reads the trigger's value back
  through `INSERT … RETURNING` (no extra query); `db_constraint=False` (the value is always copied from the
  foreign-keyed `locations_location.organization_id`; a second FK on the hottest insert path would only add a
  lookup and a validation scan); `editable=False`; NOT NULL.
- **Phase 11 transfer:** the four tables are `DERIVED_BY_DATABASE` in `transfers/services.py` — moved by the
  cascade, then **checked** (`_check_derived`): if any of her rows still names the sender, the acceptance fails
  with 500 `not_moved` and rolls back. The completeness test counts them as decided; a test disables the cascade
  trigger and sees the transfer refused with nothing moved. A pending account-closure request also moves to the
  receiver (decided ones stay as the sender's record).

**Migrations, safe on the live database** (`monitoring.0023–0025`, `alerts.0006–0008`), each step reversible
(checked: migrate back to `alerts.0005`/`monitoring.0022` and forward again, on 84,000 readings):

1. Add the nullable column (catalogue-only, no rewrite, no FK) and the triggers, so rows written from now on are
   filled.
2. Non-atomic: backfill by primary-key walk in 5,000-row transactions with the bypass on
   (`core/common/online_schema.py::touch_in_batches`; the UPDATE only fires the trigger); `CHECK (… IS NOT NULL) NOT
   VALID` → `VALIDATE` (SHARE UPDATE EXCLUSIVE: reads and writes continue) → `SET NOT NULL` (instant, the validated
   check proves it) → drop the check; `CREATE INDEX CONCURRENTLY` `(organization_id, -recorded_at)`,
   `(organization_id, -assessed_at)`, `(organization_id, status, -raised_at)`, `(organization_id, created_at)`.
3. Atomic: drop and re-create the policy in one transaction.

Locally the whole `migrate` (both apps, 84,000 readings + 84,000 assessments backfilled) took **≈ 9 s**. The live
demo database holds a few hundred readings.

`scripts/verify_rls.py` gains six checks: every hot policy compares `organization_id` (no join), the four derive
triggers and two cascade triggers exist, no reading's column differs from its chain, each table reads 0 rows
unscoped, and after a real transfer her alert and its event are the receiver's only.

### EXPLAIN review (`scripts/explain_hot_queries.py`)

23 query shapes of the list endpoints, dashboard KPIs, worklist, readings and reports, run with `EXPLAIN (ANALYZE,
BUFFERS)` **as a NOBYPASSRLS role** with the tenant set (RLS cost only shows for such a role), median of 7 runs.
"before" = the Phase 13 indexes dropped and the join policies restored, inside a rolled-back transaction; "after" =
as migrated. Data: `seed_loadtest --hospitals 2 --patients 250 --history-days 7` (84,274 readings and assessments,
529 patients), local Postgres 16, 4 vCPU.

| # | Query | before ms | after ms | seq scans after |
|---|---|---|---|---|
| 1 | patients list (page 1) | 0.30 | 0.30 | locations_location |
| 2 | patient search (trigram) | 0.17 | 0.16 | locations_location |
| 3 | pregnancy readings (page 1) | 2.96 | 0.04 | - |
| 4 | her readings (patient app) | 3.17 | 0.23 | locations_location |
| 5 | current risk (latest by reading time) | 6.32 | 0.64 | - |
| 6 | vitals summary (7 days) | 3.09 | 0.09 | - |
| 7 | alerts list (live, page 1) | 3.75 | 0.53 | alerts_alert, locations_location |
| 8 | alerts list via RLS only | 3.05 | 0.05 | alerts_alert |
| 9 | alert events (detail) | 0.26 | 0.01 | alerts_alertevent |
| 10 | risk review queue count (KPI) | 166.84 | 20.16 | locations_location |
| 11 | unseen readings (worklist) | 0.12 | 0.10 | locations_location |
| 12 | quick lookup KPIs (pregnancies by status) | 3.18 | 2.91 | locations_location |
| 13 | report: readings in 30 days (hospital, joins) | 32.96 | 23.19 | locations_location |
| 14 | report: assessments by level (hospital, joins) | 34.41 | 27.62 | locations_location |
| 15 | report: readings in 30 days (direct column) | 1108.12 | 21.44 | - |
| 16 | report: assessments by level (direct column) | 1226.82 | 24.00 | monitoring_riskassessment |
| 17 | report: alerts by level (hospital) | 3.54 | 0.43 | alerts_alert, locations_location |
| 18 | report: escalation events (hospital) | 3.75 | 0.08 | alerts_alert, alerts_alertevent, locations_location |
| 19 | device list (hospital) | 0.09 | 0.12 | locations_location |
| 20 | window idempotency probe | 0.07 | 0.03 | - |
| 21 | notification unread count | 0.02 | 0.03 | organization_notification |
| 22 | care plan (current) | 0.07 | 0.07 | locations_location |
| 23 | audit log (hospital, page 1) | 0.45 | 0.43 | organization_auditlog |

Readings: every per-pregnancy read (3–6, 20) drops from 3–6 ms to under 1 ms because the policy no longer runs a
three-table subquery per row; the risk-review KPI (10) 167 → 20 ms. The remaining sequential scans are on tiny
tables (`locations_location`: 19 rows, the planner's right choice) and, after, on `alerts_alert` (55 rows).
Before/after plans of #3, #10 and #15 (abridged):

- #3 before: `Index Scan using monitoring__pregnan_053400_idx` with `Filter: ((hashed SubPlan 18) OR …)`, the subplan a
  nested loop over `locations_location` → `patients_patient` → `patients_pregnancy` (each with its own policy
  subplan) reading 250 rows and 1,769 buffers; after: the same index scan, `Filter: ((organization_id = $0) OR ($1 =
  'on'))` with two one-row InitPlans, 8 buffers.
- #10 before: per pregnancy (250 loops) a Bitmap Heap Scan on `monitoring_riskassessment` with `Filter: (… AND
  ((hashed SubPlan 18) OR …))`; after: an Index Scan on `pregnancy_id` with the column comparison in the filter.
- #15 before: `Index Scan using monitoring_vitalreading_source…` filtering all 84,274 rows through the hashed policy
  subplan (1.16 s); after: `Bitmap Index Scan on reading_org_recorded` → 42,000 rows, 880 buffers (21 ms).

**Two findings fixed on the way:**

- **JIT.** The patient list's page query has an estimated cost above `jit_above_cost` (100,000), so Postgres
  JIT-compiled it on every request: 109 ms of a 194 ms query (`EXPLAIN ANALYZE`: "JIT … Total 108.9 ms"), for a
  plan that executes in 59 ms without it. Every connection now sets `jit=off` (`DATABASES OPTIONS`, base settings;
  a user-settable GUC, so the restricted role may). Patient list over HTTP: 280 → 170 ms.
- **InitPlan policies.** Writing the settings as scalar subqueries took the live-alerts page from 3.1 to 0.5 ms and
  the 30-day hospital reading count from 34 to 20 ms compared with the plain `current_setting()` form (measured
  with the same script before adopting it).

Not changed (recommendation): the Phase 12 report aggregates still filter through
`pregnancy__patient__location__organization` (13, 14). With the new indexes, filtering on `organization_id`
directly (15, 16) is as fast without branch narrowing; a report narrowed to branches still needs the join.

### 2. Partitioning: a tested plan, not a conversion

`core/common/partitioning.py` + `manage.py partition_plan` (read-only): per candidate table its size, rows per
month, RLS/triggers, and whether it can be partitioned; `--ddl TABLE` prints the shadow-and-swap cut-over built from
the live catalogue (columns, indexes, outbound FKs, triggers, policy, grants); `--upkeep TABLE` prints next months'
partitions. Today:

| Table (time column) | Verdict |
|---|---|
| `monitoring_vitalreading` (recorded_at) | **blocked**: referenced by risk assessments, alert events, lab results, reading advice, care-plan section versions |
| `monitoring_riskassessment` (assessed_at) | **blocked**: referenced by `alerts_alert.assessment` |
| `alerts_alertevent`, `organization_auditlog`, `platform_admin_platformauditlog`, `monitoring_deviceevent` (created_at / timestamp) | can be partitioned |

Postgres requires the partition key in every PRIMARY KEY/UNIQUE constraint and in any FOREIGN KEY that references a
partitioned table. Readings/assessments would need `(id, recorded_at)` keys and a time column beside every
`reading_id` / `assessment_id` in five referencing tables — a rewrite of the hottest tables and their neighbours.

**The cut-over** (generated, see `--ddl`): `CREATE TABLE <t>_p (LIKE <t> …) PARTITION BY RANGE (<col>)`, `PRIMARY KEY
(id, <col>)`, the same indexes, outbound FKs and triggers on the parent, a DEFAULT partition plus one per month,
the parent's RLS policy copied, **every partition with RLS enabled and forced and no policy** (a direct read of a
partition returns nothing; access goes through the parent's policy), grants to `momcare_app`, `INSERT … SELECT`,
rename. **Tested** (`core/organization/tests/test_phase13_partition_plan.py`): the generated DDL for
`organization_auditlog` is executed on the test database inside the test's transaction — the table becomes
partitioned, every row is kept (a 400-day-old one lands in DEFAULT), Django keeps writing through the ORM, a month's
query touches exactly one partition (`EXPLAIN`), hospital A sees its 3 rows, B its 1, an unscoped session 0, a
partition read directly 0, and the upkeep DDL adds the next months idempotently.

**For a large table**, not in one transaction: build the shadow, copy month by month (`INSERT … SELECT … WHERE col
>= m AND col < m+1`, short transactions), keep a trigger on the old table forwarding new rows during the copy, then a
short final lock to copy the tail and rename. Or attach the old table whole as one historical partition after adding
`CHECK (col < first_month)` NOT VALID + VALIDATE. **Upkeep** must run as the table owner (the restricted role has no
DDL): from the release step (`migrate`'s owner connection) or a cron with `MIGRATION_DATABASE_URL`, at least a few
months ahead — a DEFAULT partition holding rows of a month blocks creating that month's partition.

**For readings/assessments**, in order: (a) slim the assessment row (store `bounds_snapshot` once per change, not
per row — Phase 5 measured 0.67 KB of 1.9 KB); (b) add `reading_recorded_at` to the five referencing tables and
backfill, (c) switch their FKs to `(reading_id, reading_recorded_at)`, (d) partition by month with the cut-over
above. Each step is its own migration, deployable alone.

### 3. Load tests (`loadtests/scale_locustfile.py`)

Three scenarios (`Band`, `StaffDashboard`, `OcrBurst`), accounts from `manage.py seed_loadtest` (DEBUG only), the
server under `config/settings/loadtest.py` (local without DEBUG/debug toolbar, the database cache as production,
the fake OCR engine, and the per-IP anonymous/sign-in limits lifted because every simulated phone shares
127.0.0.1). `MOMCARE_WARMUP_SECONDS` keeps the sign-in ramp (PBKDF2, by design ~0.2 s CPU each) out of the measured
traffic.

**Targets (agreed here):**

| Scenario | Target load | Target |
|---|---|---|
| 10,000 bands | 10,000 / 300 s = **33 windows/s** sustained | p95 < 500 ms, 0 errors, every window stored once |
| 500 staff dashboards | 4 requests per refresh every 30 s = **67 req/s** | p95 < 1 s, 0 errors |
| OCR burst | 20 staff uploading continuously | upload answered < 1 s p95 (the OCR itself runs on the `ocr` worker) |

**Measured** (gunicorn 4 workers, local Postgres 16, Locust on the same 4-vCPU Xeon 2.1 GHz / 15 GB VM, no broker
— everything inline, as production runs today; no OpenRouter key so AI calls fail fast):

| Run | Offered | Achieved | p50 / p90 / p95 / p99 ms | Errors |
|---|---|---|---|---|
| Bands: 500 users × 60× speed (= 30,000 bands) | 100 windows/s | **19 windows/s** (saturated) | 16,000 / 24,000 / 27,000 / 29,000 | 1 × 500 (database-cache deadlock, fixed below) |
| Bands: 200 users × 30× (= 6,000 bands) | 20 windows/s | **20 windows/s** | 53 / 68 / 1,200 / 7,300 | 0 |
| Dashboards: 50 users polling every 3 s (= 500 dashboards) | 67 req/s | **16 req/s** (saturated) | 1,900 / 3,800 / 4,000 / 4,400 | 0 |
| Dashboards: 50 users every 8 s (= 190 dashboards), after the JIT fix | 25 req/s | **15.5 req/s** (saturated) | 800 / 1,800 / 2,300 / 3,700 | 0 |
| OCR burst: 20 staff, fake engine inline | ~9 uploads/s | 8.6 uploads/s | upload 49 / 59 / 66 / 210 | 0 |

The 6,000-band p95/p99 tail is the 200 phones' first windows all arriving in the same second at the end of the
warm-up (a fleet reconnecting after an outage would do the same); the steady state is p90 68 ms. Unloaded single
requests: patient list 170 ms, dashboard KPIs 370 ms (37 queries; the DISTINCT ON over the hospital's assessments
dominates), live alerts 60 ms, unread count 30 ms.

**What this says:** one 4-vCPU web container serves ~6,000 bands (20 windows/s) or ~120 open dashboards; the
targets need ~2× (bands) and ~4× (dashboards) that, i.e. more web replicas and a worker so scoring side jobs leave
the request. Before real volume: Redis (cache and broker), a `worker`, 2–3 web replicas, the dashboard KPIs cached
per hospital for the 30-second poll interval (deferred, below). The 1,000-band Phase 5 run, the dashboard run at
500 users and a Redis-backed run were not done here (one machine runs both Locust and the server).

**Found and fixed by the load test:** production's database cache had Django's default `MAX_ENTRIES = 300`. Past
300 keys (one throttle key per active user and band), every `set()` culls a third of the keys in key order —
concurrent culls deadlocked (the one 500 above), and a cull can delete the **escalation heartbeat**, so `/health/`
reads "never" and `check_heartbeats` would raise a false alarm. Now `MAX_ENTRIES = 100,000`
(`DJANGO_CACHE_MAX_ENTRIES`); Redis remains the answer at band volume.

### 4. Observability

- **Sentry** (`core/common/observability.py::sentry_options`, `request_logging.scrub_sentry_event`): before_send now
  drops request bodies, cookies, `env`, every header outside an allowlist (content-type/length, user-agent, accept,
  x-client-type), stack-frame local variables, Postgres `DETAIL` lines (they quote the values), breadcrumb data,
  `extra` and log params, and keeps only the user id; at the source, `data_collection` turns off user info, HTTP
  bodies, frame variables and SQL parameters. **Bug found:** the locked SDK is 3.0.2, which refuses the 2.x option
  `send_default_pii` with a `TypeError` — setting `SENTRY_DSN` would have stopped the production server from
  starting. A test now runs `sentry_sdk.init(**sentry_options(...))` in a subprocess with the installed SDK.
- **Slow requests:** `RequestLoggingMiddleware` logs requests slower than `MOMCARE_SLOW_REQUEST_MS` (1,000) again at
  WARNING on logger `momcare_platform.slow_requests` — method, path (never the query string), status, ms, view.
  Postgres side: `log_min_duration_statement` guidance in DEPLOY.md (Railway Postgres: `ALTER DATABASE … SET
  log_min_duration_statement = '500ms'` as the owner; parameters can be logged, so keep `log_parameter_max_length = 0`).
- **Escalation heartbeat alarm:** `manage.py check_heartbeats` / beat `common.check_heartbeats` (every 5 min) read the
  heartbeat `/health/` reports; stale > `MOMCARE_HEARTBEAT_STALE_MINUTES` (10, two missed crons) or "never" → log an
  ERROR and, if `MOMCARE_OPS_ALERT_EMAIL` is set, an email through the outbox (`EmailOutbox(audience=ops,
  organization NULL)`), at most one per `MOMCARE_HEARTBEAT_ALERT_COOLDOWN_MINUTES` (60) — the cooldown is the dedupe
  key itself, so two processes noticing at once send once. Exit code 1 when stale (a cron dashboard shows it).
  Outside production the test-inbox rule applies. It does not watch itself: DEPLOY.md describes an external uptime
  monitor on `/health/` (UptimeRobot / Better Stack free tier, keyword `"escalation": {"state": "ok"`).

### 5. API versioning and the schema

- `/api/v1/` serves the same routes as `/api/` (`config/urls.py`, a second include with instance namespace
  `api-v1`). `reverse()` returns the first match, so every URL the server builds (signed links, pagination) keeps
  `/api/`. `AuditLogMiddleware` audits `/api/v1/…` exactly like `/api/…` (`canonical_api_path`; the stored endpoint is
  the real path). The web refresh cookie is scoped to `/api/auth` (unchanged, the live portal), so cookie refresh
  stays at `/api/auth/refresh/`; mobile body tokens work under either prefix.
- **`/api/schema/` was broken** before this phase: generation raised `TypeError` on the care-plan transition views
  (an attribute named `action` holding a function, which DRF/drf-spectacular read as a viewset action name), so
  `/api/docs/` could not load. Renamed to `transition`.
- `core/common/schema.py`: `TenantAwareJWTScheme` (297 "could not resolve authenticator" warnings gone);
  `MomCareAutoSchema` documents a hand-built `APIView` as a JSON object in and out instead of an error (313 "unable
  to guess serializer" errors), makes GET operation ids unique (`…_retrieve` when the path ends in an id, `…_get`
  otherwise; 48 collisions), and takes a description only from the view's own docstring (views without one were
  described by the tenant-scoping mixin's internals); a preprocessing hook drops `/api/v1/` so each route appears
  once. Phase 13's endpoints carry real `extend_schema` request/response serializers.
- **`manage.py spectacular --validate --fail-on-warn`: 0 warnings, 0 errors** (a test runs it). Not done: request/
  response serializers for the ~310 older hand-built views — Swagger lists every path, method, parameter and auth
  for them, with the bodies in Postman.

### 6. Data rights (`modules/pregnancy/privacy`, label `privacy`)

| Table | Path | RLS (`privacy/0002`) |
|---|---|---|
| `PatientDataExport` (user, organization at request or NULL, status, asset, section_counts, times) | `organization` + `user` | `organization_id = current OR bypass` |
| `AccountClosureRequest` (user, organization at request or NULL, reason, status pending → completed \| rejected, decided_by/at, decision_note, summary; one pending per user) | `organization` + `user` | same |

**Her data export** — `POST /api/my-data-export/` → 202 (409 while one is in flight; 5/day throttle), `GET
/api/my-data-export/` (latest + a fresh 5-minute signed link). Built through `enqueue()` (task
`privacy.build_data_export`, queue default; inline without a broker) under `bypass_rls()` with every query filtered
on her account or her patient ids. One JSON file: account, profile, hospital record(s), pregnancies (with GA today),
consents + history, emergency contacts, join requests, risk counts and every level change with the app's plain
sentence, alerts in plain words (`MyAlertSerializer`), care plans as the app shows them, verified lab results,
document metadata, readings streamed row by row (no device id). Stored as `MediaAsset(category=data_export)` with
**no hospital and no patient** (no hospital list or RLS context reaches it), downloaded as an attachment through the
Phase 6 signed link, expires after `MOMCARE_DATA_EXPORT_HOURS` (24; `cleanup_media` removes the bytes, the export
reads `expired`). Audited: the request (`data-export`), each link and the download (`media-asset`).

**Account closure** — her `POST /api/my-account/closure/ {confirm: true, reason?}` → 201 (409 `already_pending`), `GET`
the latest. Her hospital's administrator decides (`/api/account-closures/` list/get/complete/reject, scoped to the
hospital, another hospital's request 404); a woman no hospital ever had is decided in the console
(`/api/platform-admin/account-closures/…`, only `organization IS NULL` rows; PlatformAuditLog). Completing removes the
login and minimises the account: deactivated, every session ended (`end_all`), password unusable, e-mail replaced by
`closed-<id>@closed.momcare.invalid`, name/phone/DOB/address/avatar/username cleared, her profile's national ID and
emergency details cleared, pending join requests withdrawn, account-level emergency contacts deactivated. **Her
clinical record is retained unchanged** (Patient keeps its own name; records are never deleted). Rejecting needs a
reason she reads. Every step is an AuditLog row (`account-closure`).

### 7. Real-time updates (SSE/WebSocket): decided — deferred

Polling stays. The portal polls a handful of cheap endpoints every 30 s (unread count 30 ms, live alerts 60 ms);
the load test shows the cost of a dashboard is the KPIs and the patient list, which a push channel would not remove
(it would still have to send them). Server-sent events need long-lived connections: gunicorn's sync workers would
each be held by one client (an ASGI server, a channel layer on Redis and per-tenant fan-out with RLS on the
subscription are each new infrastructure), on a deployment that has no Redis yet. Revisit when (a) Redis and a
worker exist and (b) an alert must reach an open portal faster than 30 s — then SSE for `alert_raised`/`escalated`
only, behind the same notification seam (`channels.notify()`).

### 8. Retention

`manage.py prune_notifications [--days N] [--dry-run]` / beat `notifications.prune` (daily): deletes notifications
**read** more than `MOMCARE_NOTIFICATION_RETENTION_DAYS` (180) ago, 5,000 per transaction; unread ones are kept
whatever their age. Never pruned: AuditLog, PlatformAuditLog, AlertEvent, OrganizationDecision, consent/band/
emergency/transfer events, the email outbox (each alert's delivery record) and anything clinical.

### Backups (DEPLOY.md "Backups and the restore drill")

Drill done locally on 2 Dec 2026 (the 142 MB development database after the load-test seed: 93,373 readings, 529
patients, 85 RLS-forced tables): `pg_dump --format=custom --no-owner --no-privileges` **1.2 s** (11.6 MB file) →
`pg_restore` into a scratch database **4.7 s** → row counts equal on 7 tables, 85 policies / 85 forced tables / 14
triggers as the source, 0 readings whose `organization_id` differs from its chain, `migrate --check` clean,
`scripts/verify_rls.py` against the restored copy **all checks passed (4 s)**. `pg_restore` loads table data in
foreign-key order, so the derive triggers find each reading's pregnancy (checked: 0 NULL).

## Builder's calls

1. **No hot table is converted to partitions in Phase 13** (the brief's instruction): readings and assessments have
   five and one inbound FKs. The four tables that could be partitioned are small today (audit log 6,859 rows
   locally); converting them now adds a DDL upkeep job (owner role only) for no measurable gain. The plan, the
   generator and a test that runs the generated cut-over are delivered instead.
2. **A trigger, not application code, keeps the copy right**, and it overwrites rather than trusts: the only way a
   column used by an RLS policy can be relied on to never drift.
3. **The cascade lives in the database too** (patient branch → other hospital, pregnancy → other patient), and the
   transfer *checks* it rather than re-writing the rows a second time (a year of band windows is ~170,000 rows).
4. **No foreign key on the copy** (`db_constraint=False`): copied from an FK'd column; saves a lookup per insert on
   the hottest table and a validation scan when the column is added.
5. **Policies read the settings through scalar subqueries** (InitPlan): measured faster, same semantics.
6. **`jit=off` for every connection**: JIT cost more than the query on the patient list. A startup parameter, so
   `DJANGO_DB_JIT_OFF=false` exists for a pooler that refuses one (then `ALTER DATABASE … SET jit = off`).
7. **Database cache `MAX_ENTRIES` 100,000** in production without Redis (heartbeat culled / deadlock at 300).
8. **Load-test settings lift only the per-IP sign-in/anonymous limits**; per-band and per-user throttles stay.
9. **`/api/v1/` is an alias, not a copy**: one set of views; the schema documents `/api/` only; the refresh cookie path
   is unchanged (live portal).
10. **Hand-built views are documented as JSON objects** rather than annotated one by one; real serializers for the new
    endpoints. Zero schema warnings is enforced by a test.
11. **Ops email bypasses `MOMCARE_ALERT_EMAILS_ENABLED`**: setting `MOMCARE_OPS_ALERT_EMAIL` is its own switch, one
    operator address, at most one email an hour per failure; the test-inbox rule still applies outside production.
12. **"Never" counts as stopped** for the heartbeat alarm (a server that has never escalated is the failure watched).
13. **The data export is JSON only** (machine-readable, the brief), holds what she can see in the app (no staff
    review fields, no device ids, no model internals), and its file belongs to no hospital.
14. **Who decides a closure:** the hospital she belonged to when she asked (it holds her record and her care); the
    platform admin only for women no hospital ever had. A pending request follows her on a transfer.
15. **Closure keeps consents and the Patient link**: her hospital may still be caring for her; withdrawing family
    alerts or emergency sharing is her own consent action, not a side effect of closing the app account.
16. **Notifications are pruned (deleted)**: they are an inbox, not a record (CLAUDE.md's "never deleted" list is
    clinical and audit data, which this never touches).
17. **SSE/WebSocket deferred** (section 7).

## Deferred / not built in this phase

- **Partitioning readings and assessments** — needs the FK rewrite above (plan in section 2) and the assessment row
  slimmed first; and partitioning the four eligible tables (no need at today's volume).
- **Switching the Phase 12 report aggregates to the direct `organization_id` filter** (EXPLAIN rows 13–16).
- **Dashboard capacity**: KPIs cached per hospital for the 30-s poll, a cheaper patient-list page (its latest-risk
  subquery sorts every assessment of each pregnancy on the page) — the dashboard target (500) is ~4× this machine.
- **Load runs at full scale**: 10,000 bands / 500 dashboards on production-like infrastructure (Redis, worker,
  several web replicas, Locust on a separate machine); an OCR burst through the real `ocr` worker with EasyOCR.
- **OpenAPI request/response serializers for the older hand-built views.**
- **An email to her when a closure is decided** (she cannot sign in afterwards); a notification to the hospital admin
  when a closure is requested (the list shows pending ones).
- **SSE/WebSocket** (section 7).
- **Railway steps** (DEPLOY.md): the ops email variable and a `check-heartbeats` cron, the external uptime monitor,
  `log_min_duration_statement`, a scheduled `pg_dump`.

## Clinical sources

No clinical number is introduced or changed. The heartbeat thresholds (10 minutes stale, 60 minutes between
emails) are operational, derived from the 5-minute escalation cron. **Nothing here has been reviewed by an
obstetrician**, and the clinical thresholds elsewhere still need that review before real clinical use.

## Verification

**Tests** (new, 47): the derived column on all four tables, read back by Django, overwritten when the application
writes another hospital, moved by the patient and pregnancy cascades and untouched by a move between branches; the
policies are the direct column and fail closed as a NOBYPASSRLS role (no tenant, another hospital, an NGO session);
hospital B's insert for A's pregnancy refused inside Postgres; the transfer refused with nothing moved when the
cascade trigger is disabled; a pending closure following her to the receiver; the transfer completeness test now
also covers rows reached through a derived table. Partitioning: readings/assessments reported blocked, the generated
cut-over run on the audit log (rows kept, ORM writes, one partition per month query, RLS through the parent, direct
partition reads empty, upkeep). Data rights (18): her export's content and what it must never contain (another
mother, the band's serial/id, model internals), the asset with no hospital/patient, audit rows, latest-only and
her-own-only, a woman with no hospital, staff 403, one in flight, expiry through `cleanup_media`, the worker task, a
failure reported not raised, the `/api/v1/` alias audited as `/api/`; closure: confirm required, once, hospital admin
lists only its own (others 404 on get/complete/reject), roles 403, completion (inactive, unusable password, e-mail
replaced, identifiers cleared, sessions ended, her token 401 at once, login refused, Patient and readings kept,
audit), rejection needs a reason she reads, decided once (409), console only no-hospital requests and PlatformAuditLog;
both tables fail closed in Postgres. Ops: heartbeat alarm (fresh → nothing; 12 min stale → one email, the second
`skipped_cooldown`; 9 min not stale; never → email; no address → log only; outside production without a test inbox →
skipped; command exit 1), notification pruning (only old read ones), the Sentry scrub of a realistic event, the
production Sentry options accepted by the installed SDK (subprocess), slow-request log path-only, `jit` off. API:
`spectacular --validate --fail-on-warn` clean, `/api/schema/` served, `reverse()` keeps `/api/`, both prefixes serve
the same view and login.

**Fault injection** (each protection removed, the named test seen failing, then restored). Application: her export
not filtered on her account; export readings not limited to her pregnancies; console list including hospital
requests; completion keeping her sessions; `/api/v1/` not canonicalised for the audit; Sentry frame locals kept; the
heartbeat alarm ignoring freshness; a pending closure left with the sender; the transfer not checking the derived
copies; `AlertEvent` removed from `DERIVED_BY_DATABASE`. **Three first injections were missed**, each because the
protection has a second layer, and caught once both layers were removed: the hospital closure list without its
explicit organisation filter (the scoping mixin still scoped it) — caught with the mixin removed too; rejection
without the service's reason check (the serializer refuses a blank reason) — caught with both; a view attribute
named `action` (the schema's own `get_description` no longer reads `view.action`) — caught with the override removed
too. The `AlertEvent` injection was also missed first: the completeness test only looked for tables pointing at
patient/pregnancy or *moved* rows; it now also follows *derived* rows, and then caught it. Database (on the test
database, restored after): the readings derive trigger dropped (every reading write then fails NOT NULL — fixture
errors) and replaced by one that trusts a provided value (both "cannot write another hospital" tests failed); the
event policy made `USING (true)`; the closure policy made `USING (true)`; the patient cascade trigger disabled.

**Suite and tools:** `uv run pytest -q --create-db` — 2781 passed, 5 skipped (2734 before this phase; the first full run caught two log-capture tests that only failed after another test re-applied `LOGGING`, fixed with a fixture); `ruff check .` clean; `ruff format` on changed files; `mypy momcare_platform` no
issues (828 files); `lint-imports` 2 kept, 0 broken; `makemigrations --check` no changes;
`manage.py spectacular --validate --fail-on-warn` 0 warnings / 0 errors; `scripts/verify_rls.py` all checks passed
(six new Phase 13 checks), also against the restored backup.

**Against a running server:** `scripts/api_check/full_local.sh --show-errors` and `RESTRICTED=1 …` (server as a
NOBYPASSRLS role): **441 ok each** (429 before + 12 new); every request in `My Data`, `Account Closures` and
`Platform Admin — Account Closures` 2xx (Request My Data Export 202 ready inline, Get My Data Export 200 with a
link, Request Account Closure 201, Complete/Reject 200 as the hospital admin and the platform admin). The only ERR
lines are the three AI requests answering 503 without an OpenRouter key locally — no new ones. The load-test runs
above were against gunicorn (4 workers) with the same code.
