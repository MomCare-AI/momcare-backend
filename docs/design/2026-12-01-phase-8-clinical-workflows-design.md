# Phase 8: Clinical workflows — symptoms, medicines, appointments, instructions

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-8-clinical-workflows` (stacked on Phases 0–7)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 8" (decisions D18, D19; MC-004, MC-011,
MC-025…MC-036, MC-041…MC-045). Plan: this document.

## Goal

The day-to-day doctor and patient features from the scope documents: she can say how she feels (and a danger sign
reaches a clinician as an alert), confirm her medicines, book her visits, read her doctor's instructions and her
weekly tips, and see all of it on one home screen; staff get the symptom feed, the compliance timeline, the calendar,
the instruction composer and two new care activities.

## What was built

Four new apps under `modules/pregnancy/` (dependency direction modules → core holds; `lint-imports` green) and one
model-less package, sharing two small view bases in `modules/pregnancy/shared.py`:

- `StaffScopedView` — hospital staff; querysets scoped to the caller's hospital (mixin + RLS) **before** any lookup;
  pregnancies/patients looked up through `patient__location__organization`; another hospital's row is 404.
- `HerView` — the patient app; her hospital first, then `patient__user = request.user`, so another woman's row (even
  at the same hospital) is 404. Monitoring writes need her enrolled pregnancy (D18) → 403 `enrolment_required`.

### 1. Symptom / danger-sign reports (`symptoms`, MC-026)
- **Catalogue in code** (`symptoms/catalogue.py`), en + ur labels, severity per sign, source per sign:
  | Severity | Signs | Alert |
  |---|---|---|
  | `emergency` ("go to hospital now") | vaginal bleeding; convulsions; severe headache with blurred vision; fever and too weak to get out of bed; severe abdominal pain; fast or difficult breathing; baby moving less / not at all; waters breaking / fluid leaking | High |
  | `urgent` ("health centre as soon as possible") | fever; abdominal pain; feeling ill; swelling of fingers, face or legs | Medium |
- `SymptomReport`: pregnancy, `signs` (codes), `note` (≤1000), `severity` (worst sign), `vitals_snapshot` (her latest
  reading at that moment: values, time, source, the level it was scored at — `null` when she has none), `alert`,
  `reported_by`, `reported_at`. Never edited or deleted.
- A danger sign raises a **symptom-source alert** through the new `alerts.services.raise_source_alert()` (D19): the
  alert's new `reason_text` names the sign(s) ("Reported danger sign: Vaginal bleeding") because a symptom alert has no
  assessment. One live alert per pregnancy per source still holds: a second report folds into the live alert (new
  event kind `updated`), a worse one sharpens it (`worsened`, acknowledgement reset, ladder re-notified). It goes
  through the existing ladder and P1 email rules (family email for High only, with consent), and **only a clinician
  closes it** (`sync_alert_for` never touches non-vitals alerts; resolve stays `IsClinician`).
- **No RiskAssessment is ever written by a symptom** (D19) — tested.
- Without a danger sign (a note only) the care team gets an in-app `symptom_reported`; she always gets
  `symptom_received` in her feed with the advice text.
- API: web `GET /api/symptom-reports/` (`?patient`, `?pregnancy`, `?severity`, `?from`/`?to`, `?assigned_to=me`),
  `GET /api/symptom-reports/{id}/`; mobile `GET|POST /api/my-symptoms/`, `GET /api/my-symptoms/{id}/`; both
  `GET /api/meta/danger-signs/`. Her serializer carries no alert internals or vitals.

### 2. Medicine adherence (`adherence`, MC-027/028)
- `MedicationSchedule` (one per `CarePlanMedication`): `times` (1–6 HH:MM, her location's zone), `start_date`
  (today or later), `end_date`. Written only by a **provider** (as medicines are); stopped = deactivated.
- `MedicationDose`: one row per time per day, generated when first needed (her today screen, the staff timeline, the
  sweep; `bulk_create(ignore_conflicts)` on a unique index). She confirms **taken / skipped**, for today or yesterday
  only. A dose never confirmed by the end of its day reads as `missed` (derived).
- `MedicationMissedFlag`: three completed days in a row each with a dose not taken → one flag (partial unique index:
  one open per pregnancy), one `medication_missed` notification to the care team and one `medication_reminder` to
  her. Her next **taken** dose clears it. Hourly beat task `adherence.sweep_missed_medication` / command
  `check_medication_adherence`.
- Care activity **`?care_activity=medication_missed`** on `GET /api/patients/` and in `dashboard-kpis`.
- API: web `GET|PUT|DELETE /api/care-plans/{plan}/medications/{med}/schedule/`,
  `GET /api/pregnancies/{id}/medication-adherence/` (per-day green/red summary, counts, adherence %, open flag);
  mobile `GET /api/my-medicines/doses/?date=`, `POST /api/my-medicines/doses/{id}/confirm/`.

### 3. Appointments (`appointments`, MC-029…031, MC-045)
- `AvailabilitySlot`: staff member, location, start/end (≤12 h, future), optional type, **capacity 1** (check
  constraint), no overlap per staff member (checked under a lock on the staff row). A hospital admin manages anyone's;
  a clinician only their own. Withdraw = deactivate (409 while booked).
- `Appointment`: types `anc_visit|lab|ultrasound|review`; statuses `booked|rescheduled|cancelled|completed|no_show`;
  time/place/person copied from the slot. **No double booking, twice:** `select_for_update` on the slot while booking
  and a partial unique index (one booked/completed/no-show appointment per slot); an `IntegrityError` race answers 409.
- Reschedule = old row `rescheduled`, new row booked with `rescheduled_from` (history kept). Cancel frees the slot.
  No-show only once the appointment has started; complete through `PATCH {status: completed}`.
- Reminders 24 h before: in-app to her and the staff member, plus an email to her through the Phase 7 outbox
  (`EmailOutbox.audience = patient`, same P1 switches and test inbox), once per appointment (`reminder_sent_at`
  claimed under a row lock). Beat `appointments.send_reminders` every 15 min / command `send_appointment_reminders`.
- Care activity **`?care_activity=appointment_no_show`**: a no-show in the last 30 days with nothing booked or
  completed since.
- Notifications: whoever did not make a change hears about it (`appointment_booked|rescheduled|cancelled`).
- API: web `GET|POST /api/availability-slots/`, `GET|PATCH|DELETE /api/availability-slots/{id}/`,
  `GET|POST /api/appointments/` (calendar `?from&to&staff&location&status&patient&type&assigned_to=me`; POST = staff
  book for a patient), `GET /api/appointments/today/`, `GET|PATCH /api/appointments/{id}/`,
  `POST …/{id}/cancel|reschedule|no-show/`; mobile `GET /api/my-appointments/available-slots/`,
  `GET|POST /api/my-appointments/`, `GET /api/my-appointments/{id}/`, `POST …/{id}/reschedule|cancel/`. Her
  serializer has no staff notes or MRN. No fees (D2).

### 4. Patient instructions (`guidance.PatientInstruction`, MC-033/035)
One-way care advice / medicine reminder / diet note, written by a clinician, history kept (withdraw = deactivate:
hidden from her, kept for staff). She is told (`instruction_received`), can list and mark read. **There is no reply
endpoint**, on purpose (CLAUDE.md: nobody watches a reply channel; urgency goes through readings, symptoms and
alerts) — a test pins the 405. API: web `GET|POST /api/pregnancies/{id}/instructions/`,
`GET|DELETE …/instructions/{id}/`; mobile `GET /api/my-instructions/`, `POST /api/my-instructions/{id}/read/`.

### 5. Patient app home (`home`, MC-036) and profile completeness (MC-004)
`GET /api/my-home/` in one call: pregnancy (EDD, gestational age, week, trimester), latest vitals with the assessment's
status labels, current risk with its plain reason and the contact message, band status, today's tasks (doses,
today's appointments and the next one, exercise items with done flags, pending lab reviews), unread notifications and
instructions, the profile flag and this week's tips. Before enrolment: `enrolled: false` + unread count. Absent values
are `null`. `clinical_baseline` is also on `GET|PATCH /api/patients/{id}/` (core, `patients/baseline.py`, readings
reached via `apps.get_model`).

### 6. Exercise completion (`adherence.ExerciseLog`, MC-025)
She marks an activity of her **current** plan's exercise section (doctor edits applied) done or undone for today or
yesterday — one row per item per day. Staff: `GET /api/pregnancies/{id}/exercise-logs/`. Mobile:
`GET /api/my-exercise/`, `POST /api/my-exercise/log/`.

### 7. Weekly tips (`guidance.PregnancyTip`, MC-036/011)
Platform content (no RLS, like geo), 11 tips seeded by migration `guidance.0003` from `guidance/tips_seed.py`, each
with a week range, en + ur text and a named source link; `GET /api/my-tips/?week=` (default her current week).

### Data / migrations
`symptoms.0001-0002`, `adherence.0001-0002`, `appointments.0001-0002`, `guidance.0001-0003`,
`alerts.0004` (`Alert.reason_text`, event kind `updated`), `notifications.0004` (new types/targets, outbox audience
`patient`). Every tenant table carries `organization` and has **RLS fail-closed** (ENABLE + FORCE + the
`app.current_org_id` policy with the bypass flag), extended in `scripts/verify_rls.py`.

### New notification types (Phase 7 producers)
`symptom_reported`, `symptom_received`, `medication_missed`, `appointment_booked`, `appointment_rescheduled`,
`appointment_cancelled`, `instruction_received`; `appointment_reminder` and `medication_reminder` now have producers.
Targets `symptom_report`, `instruction`, `pregnancy`.

## Clinical sources

| Item | Source |
|---|---|
| Danger signs and their two severities | WHO, *Pregnancy, Childbirth, Postpartum and Newborn Care: a guide for essential practice* (PCPNC), 3rd ed. 2015, ISBN 978 92 4 154935 6 — **C14–C15 "Develop a birth and emergency plan → Advise on danger signs"**: "go to the hospital or health centre immediately… vaginal bleeding; convulsions; severe headaches with blurred vision; fever and too weak to get out of bed; severe abdominal pain; fast or difficult breathing" and "go to the health centre as soon as possible… fever; abdominal pain; feels ill; swelling of fingers, face, legs". |
| Reduced fetal movement, waters breaking (marked emergency) | PCPNC **C7** ("If no fetal movement"; "If ruptured membranes and no labour"); NHS "Your baby's movements" and "Signs that labour has begun" (contact the maternity unit straight away). |
| Tips | WHO ANC recommendations 2016 (first contact ≤12 weeks, 8 contacts, daily iron + folic acid); WHO physical activity guidelines 2020 (150 min/week moderate); NHS vitamins (400 µg folic acid to 12 weeks), alcohol, baby's movements (first felt 16–24 weeks; tell the team if none by 24), reducing the risk of stillbirth (sleep on your side from 28 weeks; report changed movements straight away), signs of labour; PCPNC C14–C15 (birth and emergency plan). Links are stored on each tip. |

**How they were checked:** web searches on 1 Dec 2026 confirmed the PCPNC danger-sign list and its two tiers (via the
WHO-derived NCBI training material, NBK304178), the PCPNC table of contents (C7, C14–C15) and the NHS movements /
side-sleeping pages. The full PCPNC PDF and the NCBI pages could **not** be opened from this environment (the hosts
are outside the session's network allowlist), so the wording is checked against search extracts and the guide's
well-known text, not against the PDF page itself. The WHO 2016/2020 and NHS vitamin/alcohol/labour statements are
the standard published recommendations, not re-opened today. **Urdu labels and tips are our own, unreviewed
translation. Nothing here has been reviewed by an obstetrician** — required before real clinical use.

## Builder's calls

1. **Four apps + one package** (`symptoms`, `adherence`, `appointments`, `guidance`, `home`) rather than one big app:
   each has its own models, RLS migration and tests; `home` has no models so it is not an app.
2. **Severity tiers follow PCPNC's two instructions**: "immediately" → `emergency` → High alert; "as soon as possible"
   → `urgent` → Medium alert. Reduced fetal movement and waters breaking are `emergency` (NHS: contact straight away).
3. **A symptom alert names the symptom in a new `Alert.reason_text`** (the alert's `reasons`), since it has no
   assessment; her app still shows only "a symptom you reported" (Phase 7 plain words).
4. **A second danger sign folds into the live symptom alert** (event kind `updated`; re-notify only if worse), to keep
   one live alert per source (Phase 3 rule) and avoid alert fatigue.
5. **Symptom alerts use the existing ladder and P1 email rules unchanged**, including the family email for a High
   symptom alert (with `family_alerts` consent) — the family text says only "a symptom she reported".
6. **A report without a danger sign still notifies the care team in-app** (`symptom_reported`), so a free-text worry
   is never silently filed.
7. **The vitals snapshot is the latest reading** (whatever its age) with its recorded time, not a window average:
   the clinician sees exactly what she had and how old it was.
8. **A missed day** = a day with at least one scheduled dose not confirmed taken (skipped counts as not taken). Three
   completed days in a row → flag. Only a **taken** dose clears it.
9. **Doses are generated lazily** (screen, timeline, sweep) instead of a nightly pre-generation task; the hourly sweep
   guarantees the days she never opened still exist to be counted.
10. **She confirms doses for today or yesterday only**; a schedule cannot start in the past (otherwise days nobody was
    asked about would show as missed).
11. **The missed-medicines care activity uses an open flag** rather than a pure snapshot, because "3 days in a row"
    depends on each woman's own time zone; it still has no review/status workflow (cleared automatically).
12. **Appointment types are fixed in code** (`anc_visit|lab|ultrasound|review`); a slot may be typed or open to any
    type. Capacity is 1 (DB check), as the brief says.
13. **Reschedule makes a new row** pointing back (`rescheduled_from`), the old one becomes `rescheduled`.
14. **Staff may also book for a patient** (`POST /api/appointments/`), and may reschedule; the brief listed only the
    patient side, but the calendar is not usable without it.
15. **Slots: admin manages anyone's, a clinician only their own;** every staff role reads the calendar.
16. **No-show care activity** = a no-show in the last 30 days with nothing booked or completed since.
17. **Appointment reminder email goes through the Phase 7 outbox** with a new `audience = patient` and the same
    switch (`MOMCARE_ALERT_EMAILS_ENABLED`) and test inbox — so it is off in production until the alert-email switch is
    turned on. Non-critical (no mute preference exists for patients, so it is sent when the switch is on).
18. **Instructions are written by clinicians only** (`IsClinician`), like alert acknowledgement: advice is clinical,
    and a hospital administrator need not be a clinician. Withdrawal hides it from her but keeps it for staff.
19. **Baseline (MC-004)** = date of birth, EDD, gravida, blood group, and a hemoglobin and a blood glucose value
    measured in this pregnancy (D20's compulsory first-visit inputs plus dating and history).
20. **Tips are platform content without RLS**, edited only in Django admin (never deleted); one or two per stage.
21. **Exercise logs only for items in her current plan**, today or yesterday; toggling updates the one row.
22. **Date ranges**: staff calendar `from`/`to` in the hospital's zone (default 7 days, ≤62); timelines ≤92 days.

## Deferred / not built in this phase

- **Medicine reminders at dose times** (a push/in-app nudge at 08:00): needs push (D12 deferred it) or a minute-level
  sweep per woman's zone; today she gets the checklist and the missed-days reminder only.
- **Recurring availability templates** (e.g. "every Monday 9–12"): slots are created one by one; a bulk/recurring
  creator is a front-end convenience that can come later.
- **Staff calendar month/week aggregation endpoint**: the calendar is the list with `from`/`to`; no per-day counts.
- **Symptom report acknowledgement by staff** separate from the alert: a danger sign is answered on its alert; a
  no-sign report has no "seen" state yet.
- **Urdu review** of every label and tip, and an **obstetrician's review** of the severity mapping and tips.
- **Railway crons** for the two new jobs until the beat service exists (see DEPLOY.md) — not created.

## Verification

- **Tests**: 46 new test cases (symptoms 11, adherence 16 incl. 7 parametrised validation cases, appointments 11,
  guidance 4, home 4), API-level on real Postgres; the dashboard-KPI shape test updated for the two new care activities. Full suite
  (`--create-db`): **2343 passed, 5 skipped** (4 min 45 s); the Phase 8 + patients/notifications/alerts subset re-run
  after the final formatting pass: 439 passed.
- **Fault injection** (scratch script, each protection removed → its test failed → restored), 23 checked:
  staff symptom scoping; her rows filtered on her account; symptom enrolment required; symptom alert raised; one
  live symptom alert per source; schedule write provider-only; medication scoping; dose belongs to her pregnancy;
  confirm window; one open missed flag; timeline pregnancy scoping; clinician manages only own slot; slot scoping;
  appointment scoping; booking only within her hospital; withdraw refuses a booked slot; staff notes hidden from her;
  no-show only after start; reminder once (both guards); instructions clinician-only; withdrawn instruction hidden
  from her; home is patients only; and the **partial unique index on appointment slots** (dropped in the test
  database → the double-booking test failed → recreated → passed).
- **RLS**: `uv run python scripts/verify_rls.py` — all checks passed, including the 8 new tables (unscoped 0, scoped
  to hospital A exactly its own 1) and `guidance_pregnancytip` having no RLS by design.
- **Running server**: `scripts/api_check/full_local.sh --show-errors` (fresh database, `runserver`, newman): every
  Phase 8 request in both collections answered 2xx (web Symptom Reports, Medication Adherence, Appointments, Patient
  Instructions; mobile My Symptoms, My Medicines, My Exercise, My Appointments, My Instructions, Home, Tips; Meta →
  List Danger Signs in both). The only ERR lines are the three documented AI 503s without an OpenRouter key.
- `ruff check .`, `ruff format`, `mypy momcare_platform`, `lint-imports`, `makemigrations --check --dry-run`: clean.
