# Phase 5: Device data ingestion with 5-minute windows (simulator)

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-5-device-ingestion` (stacked on Phases 0–4)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 5" (decisions D4, D5, D18, D20). Plan: this document.

## Goal

Band data reaches the risk engine the way the paper describes it: one **median** per vital per 300-second window,
forwarded by her phone (D4), from a simulator now (D5) and the real band in Phase 15. Only an enrolled pregnancy
can be monitored (D18), and the model scores every window (D20).

## What was built

### 1. Band-model catalogue (MC-005)
`DeviceModel` (`monitoring_devicemodel`): `manufacturer`, `model_name` (unique together, case-insensitive),
`vitals_supported` (list of codes), `clinically_validated`, `notes`, `is_active` (Deactivatable). **Not tenant
data**: no organization, no RLS (like the geo tables); platform admin edits it, every hospital reads the active
entries. `is_approved` = active and clinically validated. A band whose model is missing, retired or not validated
**can still pair**; every reading from it carries `unverified_device=True`, and `GET /api/my-device/` returns a
`warning` sentence for the app.

### 2. The band (`Device`) and its history
New columns: `model` (FK, nullable, PROTECT), `paired_at` (her app's claim), `last_seen_at` (anything from the
band), `last_data_at` (end of the newest window with a measurement), `battery_pct`, `firmware`,
`connection_status` (connected / disconnected / unknown). Statuses faulty / lost / returned / in_stock can now be
set through the API (`POST /api/devices/{id}/status/`); a worn band marked faulty/lost/returned comes off the
pregnancy at once and its pairing ends.

`DeviceEvent` (`monitoring_deviceevent`, RLS on `organization_id`): append-only history (paired, unpaired,
status_changed) and her app's **notices** (low_battery, offline) — resolved (`resolved_at`), never deleted.

**Ownership (D18).** Owner = `Device.organization`, which is also the RLS path; nothing else changes today.
Phase 10A design, recorded here so it only fills in the NGO side:
- add a nullable `Device.ngo` FK and a check constraint "exactly one of `organization`/`ngo`" (so
  `organization` becomes nullable then, not now — making it nullable today would weaken every existing policy);
- the `monitoring_device` policy becomes `organization_id = current_org OR ngo_id = current_ngo` (the NGO
  session variable Phase 10A introduces); `monitoring_vitalreading`, `monitoring_riskassessment` and alerts keep
  their hospital-only policies, so an NGO session never sees a reading (D18: "the NGO sees only battery and last
  sync") — by construction, not by a filter;
- an NGO-owned band is still worn by a *hospital* pregnancy (enrolment required), so `assigned_pregnancy` keeps
  pointing at hospital data and readings stay hospital-owned.
No placeholder column was added now (the brief: no Ngo model in this phase).

### 3. Pairing (her app; enrolment required)
- `GET /api/my-device/` → `{enrolled, pregnancy_id, device, warning, notices}` (200 also before enrolment).
- `POST /api/my-device/pair/ {serial_number}` → the band must be registered by **her** hospital, and either
  already handed to her pregnancy by the hospital, or in stock / returned. One band per pregnancy (409 if another
  is on it). Unknown, another hospital's, another woman's, faulty or lost bands all get the **same 404 message**.
- `POST /api/my-device/unpair/` → the band leaves her pregnancy as `returned` and can be paired again.
- Every route resolves through **her** active pregnancy (`patient__user = her`, scoped to her hospital by the
  scoping mixin). There are no ids in these URLs, so there is nothing to probe with. No active pregnancy → 403
  `code: enrolment_required`.

### 4. Ingestion: `POST /api/my-device/windows/`
- 1–12 windows per request; `Content-Encoding: gzip` accepted; **1 MB cap after decompression** (inflated with a
  length limit, so a gzip bomb is refused with 413 without being expanded); NaN/Infinity refused (they compare
  false with every limit). A malformed batch is refused whole (400, nothing stored).
- **Window rule** (`vitals/ingestion.py`, pure functions): per streamed vital (heart_rate, spo2, temperature,
  respiratory_rate), values outside the plausibility limits (`VITAL_LIMITS`, the platform's one table) are
  dropped; **≥ 150 of 300 usable → median**, else the vital is empty for the window. `sample_counts` records per
  vital `{slots, received, usable, implausible, used}`; `window_quality` = complete / partial / insufficient
  (no stream usable, but BP or scores are) / empty (nothing usable).
- **BP** = the last valid pair measured inside the window (both values plausible, systolic > diastolic).
- **Stress / activity** = the band's latest score in the window (0–10; out of range dropped). **Steps / sleep
  minutes** stored for display only.
- One `VitalReading(source=device, window_start, window_end, recorded_at=window_end, sample_counts,
  window_quality, unverified_device, steps, sleep_minutes)` per window, scored by the normal `post_save` signal
  (Phase 3 engine, the reading just saved — so late and out-of-order windows get their own row judged against
  what stood at their own moment).
- **Idempotent** on (device, window_start): a repeat returns the stored result (same `reading_id` and
  `risk_assessment_id`), 200. Backed by a partial unique constraint `one_reading_per_device_window`; a racing
  duplicate inside a savepoint becomes a "duplicate" result, not a 500.
- Per-window `rejected` (the phone should drop, not retry): window ends in the future (beyond the 5-minute clock
  allowance), or ends before the band was handed to her (`assigned_at`).
- **Throttle per band** (`DJANGO_THROTTLE_DEVICE_UPLOAD`, default 120/hour; status pings
  `DJANGO_THROTTLE_DEVICE_STATUS`, 60/hour), keyed on her paired band's id.
- Response: `{device_id, unverified_device, created, duplicates, rejected, results: [...]}`; 201 when anything
  was stored, else 200.

### 5. Status and notices
- `POST /api/my-device/status/ {battery_pct, firmware?, connected?}`. Battery < 20% opens **one** low-battery
  notice; ≥ 20% resolves it.
- **No data for > 4 h**: `devices.check_device_offline()` — beat task `monitoring.check_device_offline` every
  15 minutes (`CELERY_BEAT_SCHEDULE["check-device-offline"]`) and the cron-compatible command
  `manage.py check_device_offline`, both under `bypass_rls()`. Opens an `offline` notice for her and a hospital
  `Notification` (`device_offline`, `related_object_id` = patient) for the care team; idempotent while the notice
  is open; data arriving resolves her notice.

### 6. Hospital side (web `Devices`)
`GET/PATCH /api/devices/{id}/` (detail with `recent_events`; PATCH = model, acquisition, notes — never serial or
status), `POST /api/devices/{id}/status/`, `GET /api/devices/{id}/coverage/?months=6` (days per month with at
least one measured window, in the wearer's clinic timezone), `GET /api/device-models/` (active catalogue for the
register picker). Any hospital staff role (as the existing device list). Scoped before lookup: another
hospital's band is 404. Existing register / assign / unassign are unchanged (register gains optional `model`).

### 7. Platform admin
`/api/platform-admin/device-models/` (list with `is_active`/`search`, create) and `/{id}/` (get, patch, delete).
Delete refuses (409) a model bands are registered with: retire it with `is_active=false`.

### 8. Simulator
- `vitals/simulator.py` (framework-free): scenarios **normal, gradual_hypertension, sensor_dropout,
  offline_buffering, out_of_order**, and `upload_plan()` — the order her phone would send (offline buffering
  sends the buffer 12 at a time and re-sends the last batch; out-of-order sends batches newest first, shuffled).
- `manage.py simulate_band --email … --scenario … [--windows N] [--setup-only]` (DEBUG only) registers, hands over
  (backdated to before the first window) and pairs a band, then streams through `ingestion.ingest_windows`.
- `scripts/band_simulator.py`: the same over HTTP — mobile token login, pair, upload (optionally gzip), Get My Device.
- `loadtests/band_locustfile.py`: one Locust user per band.

## Data model

| Table | Change |
|---|---|
| `monitoring_devicemodel` | new; no RLS (platform reference data) |
| `monitoring_device` | + model, paired_at, last_seen_at, last_data_at, battery_pct, firmware, connection_status; RLS unchanged |
| `monitoring_deviceevent` | new; RLS on `organization_id` (`organization/0038`) |
| `monitoring_vitalreading` | + window_start, window_end, sample_counts, window_quality, unverified_device, steps, sleep_minutes; unique (device, window_start) where window_start set; RLS unchanged |
| `organization_notification` | new type `device_offline` |

## Builder's calls

1. **Temperature unit**: the band sends **°C** (as wearable sensors do); plausibility uses `VITAL_LIMITS`'
   80–115 °F converted (26.7–46.1 °C); the median is converted to °F for storage, because the model and every
   threshold use °F.
2. **Stress/activity mapping**: the simulator emits the model's 0–10 scales directly. For Phase 15 the proposed
   mapping is linear from the vendor's range (e.g. a 0–100 stress index ÷ 10; activity from the vendor's
   0–100 activity/intensity score ÷ 10), to be confirmed against the real band's documentation then — not built.
3. **`recorded_at` = window end**: the moment the window's values were all known; keeps clinical-time ordering
   sensible for late windows.
4. **Empty windows are stored but not scored** (and do not move `last_reading_at`): with nothing measured the
   model would judge her age and carried-forward labs alone. D20 ("the model scores every window") is read as
   every window that carries a measurement; this keeps "absent is not zero".
5. **Custody guard**: a window that ends at or before `Device.assigned_at` is rejected, so a band's internal
   buffer from a previous wearer can never land on her record. A window overlapping the hand-over is accepted.
6. **Uploads need `paired_at`**: the hospital handing over a band does not prove her phone talks to it.
7. **Pairable statuses** = in stock or returned (or already on her pregnancy). Unpair sets `returned` (with the
   hospital to check in) and can be re-paired; staff unassign also clears the pairing.
8. **Batch errors vs window rejections**: shape errors refuse the whole batch (a client bug); time-based problems
   reject only that window (data the phone should drop, never retry forever).
9. **Window alignment is not required**: idempotency is on the exact `window_start` the band reports.
10. **Plausibility for display values** (not clinical): steps ≤ 3,000 per window (~10/s), sleep ≤ 5 minutes per window.
11. **Notices on `DeviceEvent`** until Phase 7's patient notification model; staff side on the existing
    org-wide `Notification` feed (no per-person targeting until Phase 7).
12. **Offline check every 15 minutes** for a 4-hour threshold (`OFFLINE_AFTER`); counts from `last_data_at`,
    else `paired_at`; bands never paired are not expected to send anything.
13. **Low battery = below 20%** (roadmap); one notice per episode.
14. **Catalogue delete** only when unused (409 otherwise); retiring keeps history meaningful.
15. **Throttle defaults** 120 uploads/hour and 60 pings/hour per band: a day's offline backlog (288 windows =
    24 requests) drains in minutes.
16. **No server-side enforcement of the `band_pairing` app feature switch** (Phase 4): it tells the app whether
    to show the screen; the endpoints are safe on their own.

## Deferred / not built in this phase

- **Skin vs core temperature (needs a decision before Phase 15)**: a wrist sensor reads skin temperature,
  typically several degrees below core. The safety net's MEOWS line (< 35.0 °C = High) would fire on most real
  windows. The simulator emits core-like values. Phase 15 must either convert with the vendor's validated
  algorithm or exclude band temperature from the net — an obstetrician/clinical-engineering decision, not mine.
- Real band integration and vendor raw→score mappings (Phase 15).
- NGO-owned bands (Phase 10A; design above). NGO coordinator "no data" notice (Phase 10).
- Patient notification model / push (Phase 7); per-person staff targeting of the offline notice (Phase 7).
- Monthly partitioning, `bounds_snapshot` de-duplication, rollups/retention (Phase 13; see the estimate below).
- The AI summary and care-plan hooks still run per scored window (debounced/state-keyed since Phase 2); a
  "skip unchanged windows" gate for care plans is a Phase 13 option if the worker queue grows.
- A full 1,000-band HTTP Locust run (see Load check: a 50-band run was done).

## Data volume (288 windows / day / patient)

Measured on the local database (`pg_column_size`, 37 simulated windows): a device `VitalReading` row ≈ **0.94 KB**,
its `RiskAssessment` ≈ **1.9 KB** (of which `bounds_snapshot` ≈ 0.67 KB). With index entries (≈ 11 indexes per
table, ~40 B each with UUID keys) ≈ **3.8 KB per window**.

| Per 10,000 patients | Rows | Storage |
|---|---|---|
| per day | 2.88 M readings + 2.88 M assessments = **5.76 M rows** | ≈ **11 GB** |
| per month (30 d) | ≈ 173 M rows | ≈ 330 GB |
| per year | ≈ 2.1 B rows | ≈ 4 TB |

Fewer in practice (empty windows are not scored; bands come off at night/charging), but the order of magnitude
is why Phase 13 must partition by month and slim the assessment row (store `bounds_snapshot` once per change,
not per row) before real deployment at scale.

## Load check

- **In-process** (`ingest_windows`, 100 bands × 10 windows = **1,000 windows**, local Postgres, broker set so AI
  jobs are queued, rolled back afterwards): **68.1 s total, 14.7 windows/s, median 63 ms, p95 89 ms, max 834 ms
  per window** (parse + median + insert + model + safety net + alert sync + hooks). 1,000 real bands need
  1,000 / 300 s = **3.3 windows/s**, so one process has ~4× headroom.
- **HTTP** (`loadtests/band_locustfile.py`, `runserver` single process, no broker so care plans ran inline, 50
  bands at 60× speed for 60 s): 332 uploads, **0 failures**, 5.5 req/s sustained (the dev server saturated:
  median latency 3.4 s from queueing). The full 1,000-band run was not done: it needs 1,000 seeded accounts and a
  production-like server (gunicorn workers + worker queue); the file is ready for Phase 13's load work.

## Clinical sources

No new clinical number. Plausibility limits are the existing `VITAL_LIMITS` (Phase 1/3, "plausibility, not alarm
levels"). The window rule (300 s, ≥ 150 usable, median) and the 84-vs-92.5 example are the roadmap's / research
paper's design, not a clinical threshold. Low battery 20% and no data 4 h are product thresholds (MC-007). **Not
reviewed by an obstetrician** — including the temperature caveat above.

## Verification

- Tests added: `vitals/tests/test_phase5_window_rule.py` (19: the paper's example — 200 s at 84 + 100 s at 109.5
  → mean 92.5, median 84; 149 vs 150 usable; implausible dropped; °C→°F; last valid BP; quality; batch shape),
  `vitals/tests/api/test_phase5_my_device.py` (26: pairing, enrolment, cross-hospital/other woman, one band per
  pregnancy, one window → one scored reading, idempotent replay, out-of-order rows, < 150 usable, empty window,
  custody/future rejection, unverified flag, gzip and gzip bomb, NaN, throttle, low battery, 4-hour offline,
  unpair, **simulator drives a High alert end to end**, offline buffering stores each window once),
  `vitals/tests/api/test_phase5_devices_staff.py` (15: device detail/update/status/coverage, other hospital → 404,
  catalogue CRUD and permissions, beat schedule, offline command across hospitals, `simulate_band`).
- **Fault injection** (protection removed → named test fails → restored): custody guard; future guard; pairing
  limited to her hospital; another woman's band; her own pregnancy only (`patient__user`); active pregnancy
  (enrolment); uploads need pairing; staff device scoping; gzip size cap; NaN refusal; empty windows not scored;
  per-band throttle; unverified flag; platform-admin-only catalogue. Two removals did **not** fail their test, by
  design: the duplicate lookup (the unique constraint + savepoint still return "duplicate") and the
  one-band-per-pregnancy check in `pair_device` (`assign_device` refuses too) — defence in depth, recorded.
  Two tests were strengthened after a first injection passed (her own-pregnancy check, empty-window scoring with
  a date of birth on file).
- `scripts/verify_rls.py`: `monitoring_device` and `monitoring_deviceevent` fail closed and scope to one hospital;
  the band catalogue is readable without tenant context (all checks OK).
- Exercised against `runserver`: `simulate_band --setup-only` then `scripts/band_simulator.py --scenario
  gradual_hypertension --windows 36 --gzip` → 36 created, levels climbing to High, a High vitals alert open;
  re-running → 36 duplicates; `simulate_band --scenario out_of_order` on the same windows → 36 duplicates.
- `scripts/api_check/full_local.sh --show-errors`: 181 ok; only the three known ERRs (AI without a key → 503). All
  new requests 2xx; `Assign Device to Pregnancy` answers 400 because the seed's band is already on her pregnancy
  (one band per pregnancy), the correct answer.
- Final checks (all green): `uv run pytest -q` → **2152 passed, 5 skipped** (60 new); `ruff check .` clean;
  `ruff format` clean; `mypy momcare_platform` no issues (488 files); `lint-imports` 2 kept, 0 broken;
  `makemigrations --check` no changes; `scripts/verify_rls.py` all OK.
