# Phase 7: Notifications and email alerts (incl. family)

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-7-notifications` (stacked on Phases 0–6)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 7" (decisions D12, D21, D22; proposal P1,
adopted). Plan: this document.

## Goal

The right person hears about the right event: in the portal and the app (always), and by email for critical alerts
(D12), with the quota safeguards of proposal P1 so that the shared Resend account that made commit `da94b70` remove
alert emails entirely cannot be spent by a test server or the live demo.

## What was built

### 1. One notification model for everyone (`core/notifications`, app label `notifications`)
- `Notification` **moved** from the `organization` app (state-only migrations `organization.0040` +
  `notifications.0001`; the table `organization_notification` and its 0022 RLS policy stay) and became **per person**:
  `recipient` (staff, patient, later NGO users), `organization` = the recipient's own hospital (null before
  enrolment), `notification_type`, `message`, deep link `target = {kind, id}` (`target_kind` + `related_object_id`),
  `is_read`/`read_at`, `created_at`.
- `notifications.0002` gives every existing org-wide row one copy per active hospital-side staff member of that
  hospital (who could all see it before), keeping its read state and time, then removes the shared original.
  Verified forward and backward on a local database (an old shared row became 5 per-person rows).
- **Producers** (all through `channels.notify()`):
  | Type | To | Where |
  |---|---|---|
  | `patient_join_request` | every hospital-side role of that hospital | `organization/signals.py` |
  | `alert_raised` / `alert_worsened` / `alert_escalated` | the staff at the rung being told (D21 ladder) | `alerts/notifications.announce` via `services.notify` |
  | `lab_review_pending` | the pregnancy's care team, else the hospital admins | `labs/services.open_review` |
  | `lab_review_verified` / `lab_review_rejected` | her (with the reject reason) | `labs/services.verify/reject` |
  | `document_extraction_ready` | whoever requested the OCR (not for lab reports: the review covers those) | `media/services.run_extraction` |
  | `device_low_battery` | her | `vitals/devices.record_status` |
  | `device_offline` | her, and her care team (else admins) | `vitals/devices.check_device_offline` |
  | `care_plan_ready` | her (new or re-planned week; not a fallback retry) | `care_plans/services.generate_week_plan` |
  | `appointment_reminder`, `medication_reminder` | Phase 8 | types exist |
- Phase 5's band notices: the open `DeviceEvent` stays the **condition** (resolved when it clears; `GET
  /api/my-device/` `notices` unchanged); opening one now also sends the notification above.

### 2. Feeds
Staff (web): `GET /api/notifications/` (`?is_read=`, `?type=` comma list, `unread_count` in the body),
`GET …/unread-count/`, `POST …/{id}/mark-read/`, `POST …/mark-all-read/`. Patient (app): the same four under
`/api/my-notifications/`. Own rows only (`recipient=request.user`): another person's id → 404. The staff feed is also
tenant-scoped (mixin + RLS: a row of another hospital is hidden even if addressed to you); her feed reads under
`bypass_rls()` with the recipient filter (her pre-enrolment rows have no hospital). **The live portal's
`/api/organization/me/notifications/` and its `mark-read` are kept as aliases** of the staff views (same response
shape, plus `target`).

### 3. Emergency contacts (`patients.EmergencyContact`, MC-003)
- `name`, `relation`, `phone`, `email` (optional), `is_primary` (exactly one active per owner, partial unique index),
  `order`; soft delete (`Deactivatable`). Owner = her **record** (`patient`) or, before enrolment, her **account**
  (`user`) — exactly one (check constraint). `organization` = the patient's hospital, null before enrolment; RLS
  fail-closed (`patients.0028`).
- Rules (`patients/emergency_contacts.py`, the only writer): the first contact is primary; marking another primary
  moves the mark; at most 5; **the last active contact can never be removed** (400); removing the primary promotes the
  next.
- **Legacy fields:** `emergency_contact_*` on `Patient` and `PatientProfile` stay readable and writable for the live
  portal but are now a **mirror of the primary contact** (`sync_legacy_fields`); a legacy write (onboarding, patient
  PATCH, her profile PATCH) edits/creates the primary contact (`apply_legacy_fields`). Deprecated: drop once the portal
  reads `emergency_contacts`. Data migration `patients.0029` copied every existing single contact into a primary row.
- Onboarding: optional `emergency_contacts` list on `POST /api/patients/` (else the legacy fields become the primary
  contact). **At least one contact is required only while `MOMCARE_STRICT_ONBOARDING` is on** (off in production), so
  the live form is not broken. Patient detail returns `emergency_contacts`.
- Web: `GET|POST /api/patients/{id}/emergency-contacts/`, `GET|PATCH|DELETE …/{contact_id}/` (any hospital-side role,
  like consents; another hospital's patient, or another patient's contact through this patient, is 404).
- App: `GET|POST /api/my-emergency-contacts/`, `GET|PATCH|DELETE …/{id}/` — works before enrolment (rows on her
  account) and after (her record's rows). On enrolment (`onboard_from_join_request`) her account's rows move onto the
  new record; the copy the onboarding form made from the same details is dropped as a duplicate; her primary stays
  primary.

### 4. Alert email with the P1 safeguards (`core/notifications/outbox.py`, `alerts/notifications.py`)
- **Who:** High alerts (raise, worsen, escalation) email the staff at the rung being told — **critical**, cannot be
  muted. A Medium alert that climbs to the clinical team or the admin (nobody answered) emails them — **non-critical**,
  mutable. A Medium alert at its first rung is in-app only. Family contacts get one email per High alert.
- **`EmailOutbox`** records every decision: `queued` → `sent` / `failed`, or `skipped_cooldown`, `skipped_disabled`,
  `skipped_no_consent`, `skipped_muted`, `skipped_no_address`, with `audience`, `reason`, `critical`,
  `recipient_label`, `to_email`, `delivered_to` (the test inbox), `detail`. Shown on `GET /api/alerts/{id}/` as
  `email_deliveries` (never the body or link; no address). RLS fail-closed (`notifications.0003`).
- **One email per alert per recipient:** `dedupe_key` + a partial unique index on queued/sent rows; a repeat is
  recorded as `skipped_cooldown` (and an `IntegrityError` race lands there too).
- **Off unless switched on:** `MOMCARE_ALERT_EMAILS_ENABLED` — production default **False** (rows say
  `skipped_disabled`), True elsewhere.
- **Test inbox (P1):** every email (alert, invite, reset — in `mail.deliver_now`) goes to `MOMCARE_TEST_INBOX` when
  set, with a first line naming the real recipient. Outside production, if no test inbox is set and the backend really
  delivers (SMTP/Resend), alert/family emails are `skipped_disabled`; console/locmem/file backends need none.
- **Sending:** after the commit only (a rolled-back alert never emails), on the Phase 2 `email` queue
  (`email.outbox_send`) when a broker exists, else in-process right after the commit. The rendered body is cleared
  once the send is attempted.
- **Family (D22):** only with her `family_alerts` consent (`has_consent`); otherwise a `skipped_no_consent` row per
  contact. Body = the agreed text only: her **first name**, the hospital, the time, the reading **in plain words**
  ("Her blood pressure was higher than the safe range." — no values, units, rules, surname, MRN, ID or phone),
  "Please contact her, or her care team", the assigned doctor's name and phone (else the hospital's), and a one-time
  **"I am with her"** link. Staff bodies do not name the patient at all: level, time, plain reason, portal link.
- **"I am with her":** the link (`FRONTEND_URL/i-am-with-her?token=`) carries a Django-signed token naming only the
  outbox row; valid 24 h (`MOMCARE_PRESENCE_LINK_HOURS`). `GET /api/public/acknowledge-presence/?token=` only looks
  (mail scanners open links); `POST {token}` uses it once: `presence_confirmed_at` on the row and an `AlertEvent`
  `family_present` in one transaction, under a row lock. Used → 409, expired → 410, forged / never-sent → 404. No
  sign-in; `auth_sensitive` throttle (10/min per IP).

### 5. Preferences
`GET|PATCH /api/notifications/preferences/` (`NotificationPreference`: `email_non_critical`); `email_critical_alerts`
is always true and `false` is refused with 400. Escalation stays the existing 24/7 ladder (D21), unchanged.

### 6. Her alert history (MC-012)
`GET /api/my-alerts/` (`?status=live|open|acknowledged|resolved`): `id`, `raised_at`, `level`, `status`,
`status_text`, `reasons` in plain second-person words, `resolved_at`. Never tier, recipients, staff names, rules,
values or notes. Scoped to her hospital (mixin + RLS) and to `pregnancy__patient__user = her`.

### 7. Channel seam
`core/notifications/channels.py`: `notify(recipients, notification_type, text, target_kind, target_id, channels,
email)`. Registered: `in_app`, `email`. `PushChannel` / `SmsChannel` exist and raise `NotImplementedError`, but are
not registered: asking for them raises `ChannelNotAvailable` before anything is delivered.

## Data model
| Table | Tenancy | RLS |
|---|---|---|
| `organization_notification` (model `notifications.Notification`) | recipient's `organization` (null pre-enrolment) | existing 0022 policy |
| `notifications_emailoutbox` | alert's `organization` | `notifications.0003` |
| `notifications_notificationpreference` | none — one person's own choices, only read/written by them | none (verified absent) |
| `patients_emergencycontact` | patient's `organization` (null pre-enrolment) | `patients.0028` |
`monitoring` alerts: `AlertEvent.kind` gains `family_present` (`alerts.0003`).

## Endpoints
Web: `/api/notifications/` (+ `unread-count/`, `mark-all-read/`, `{id}/mark-read/`, `preferences/`);
`/api/organization/me/notifications/` (+ `{id}/mark-read/`) aliases; `/api/patients/{id}/emergency-contacts/[{cid}/]`;
`GET /api/alerts/{id}/` + `email_deliveries`; public `/api/public/acknowledge-presence/`.
Mobile: `/api/my-notifications/` (+ the same three), `/api/my-emergency-contacts/[{id}/]`, `/api/my-alerts/`.

## Builder's calls
1. **Alert/family emails behind `MOMCARE_ALERT_EMAILS_ENABLED`, default False in production**, True elsewhere only
   behind the test inbox or a non-delivering backend. The user could not be asked about the Resend plan and quota
   (roadmap open item); `main` auto-deploys the live API, so nothing changes there until the variable is set.
2. **Test inbox in production is opt-in** (`DJANGO_MOMCARE_TEST_INBOX`): a safe way to try alert emails on the live
   API first. Outside production it applies to every email, as P1 says.
3. **Critical = High** (raise/worsen/escalation); **non-critical = a Medium alert's escalation** to tier 2/3.
   That reads P1's "High alerts and escalations" literally and gives "mute non-critical" something to mute. A Medium
   alert at its first rung is in-app only.
4. **Cooldown is strict "one per alert per recipient"** (P1): a worsening Medium→High does not re-email a person who
   already got the Medium-escalation email; the in-app notification still arrives. `failed` rows do not count, so a
   later escalation may retry.
5. **Notification moved to its own app** rather than generalised inside `organization`: patients and (later) NGO users
   are not organisation concepts; the table name stays, so nothing in the database moved.
6. **Join-request notices go to every hospital-side role** (who could all see the org-wide notice before); care-team
   events go to the pregnancy's provider/nurse/care manager, else the hospital admins, never to nobody.
7. **In-app rows and outbox rows are inserted under `bypass_rls()`**: a producer may run in one hospital's request
   while the recipient has no hospital, and RLS checks INSERTs too. These writes read nothing.
8. **Emergency contacts before enrolment live on her account** (like Phase 4 consents) and move onto her record at
   enrolment; she manages them in the app both before and after. Staff and she edit the same rows after enrolment.
9. **Legacy single-contact columns are a mirror, not a second source**: one writer, primary contact wins.
10. **Contact removal is soft** (records are never physically deleted; an email already sent names the contact).
11. **Strict-only contact requirement** at onboarding (`MOMCARE_STRICT_ONBOARDING`, off in production).
12. **At most 5 contacts** per woman (MC-003 says "several").
13. **The family link points at the web app** (`/i-am-with-her`), which calls the public API: the backend is API-only.
    GET never consumes the token (link scanners); POST does.
14. **The token is signed, not stored**, and names only the outbox row; a link from a skipped (never sent) row is 404.
15. **Staff alert emails do not name the patient** (level, time, plain reason, portal link): email is a weaker channel
    than the signed-in portal.
16. **`document_extraction_ready` goes to whoever requested the OCR**, also when it ran inline (cheap; the portal may
    ignore it); lab-report extractions are excluded (the lab review notifies).
17. **The outbox body is cleared after sending**; no automatic retry of a failed alert email (the row says `failed`;
    the next escalation may retry).
18. **Test settings keep alert emails off** so the many tests that read `mail.outbox` (OTPs, invitations) are
    unaffected; Phase 7 tests switch them on, and a subprocess settings probe proves the real per-environment defaults.

## Clinical sources
No new clinical numbers. Alert levels, escalation timings (D21, `alerts/escalation.py`) and the safety-net bands
behind the plain-word reasons are unchanged from Phase 3 and remain **unreviewed by an obstetrician**.

## Deferred / not built in this phase
- **Push (Firebase) and SMS** — D12; seam only (`PushChannel`/`SmsChannel` not registered).
- **The web page `/i-am-with-her`** — frontend work; until it exists the link has nowhere to land, which is harmless
  while alert emails are off in production.
- **Appointment/medication reminder producers** — Phase 8 (types exist).
- **Email delivery status after the mail server accepted it** (bounces) — not tracked; `sent` means accepted.
- **Per-type in-app muting** — not asked for; only non-critical email is mutable.
- **Notification retention/cleanup** — rows accumulate; a cleanup command belongs with Phase 13 operations.
- **Dropping the deprecated `emergency_contact_*` columns** — after the portal reads `emergency_contacts`.
- **NGO recipients** — the model supports any user; NGO producers arrive in Phase 10.

## Verification
- `uv run pytest -q -p no:cacheprovider --create-db`: **2297 passed, 5 skipped** (2302 collected; 47 new in
  `core/notifications/tests/`, `alerts/tests/test_phase7_alert_emails.py`,
  `patients/tests/api/test_phase7_emergency_contacts.py`; existing notification, lab, band and onboarding tests updated
  for per-person feeds and the strict contact rule).
- `ruff check .` clean; `ruff format` on changed files; `mypy momcare_platform` no issues (563 files);
  `lint-imports` 2 kept, 0 broken; `makemigrations --check --dry-run` no changes.
- `scripts/verify_rls.py`: all checks pass, including `organization_notification`, `notifications_emailoutbox`,
  `patients_emergencycontact` (unscoped 0, scoped own 1), her pre-enrolment notification/contact hidden from a hospital
  session and reachable by bypass, and `notifications_notificationpreference` without RLS by design.
- Migrations: `notifications.0002` checked forward and backward on a local database (one shared row → one per staff
  member, read state and time kept).
- Settings probe (subprocess, like Phase 2): production starts with alert emails **off** and no test inbox; both can be
  turned on by environment; local is on with a 24 h link.
- **Fault injection** — each protection removed, its test seen to fail, restored: cooldown, consent gate, the
  emails-off switch, no-test-inbox-outside-production, the test-inbox redirect, muting non-critical, critical cannot
  be muted, presence link single use, expiry, only-for-sent-rows, PHI in the family body, `my-alerts` own-only, staff
  feed recipient filter, staff feed tenant scope, her feed recipient filter, last-contact guard, contact owner scoping,
  strict contact requirement (18/18 failed as expected).
- Running server: `scripts/api_check/full_local.sh --show-errors` (fresh database, `runserver`, newman): every new
  request answers 2xx — Notifications (6), Public (Check Presence Link 200, Acknowledge Presence 200 with the seed's
  real token), Patients → emergency contacts (5, Delete 204), mobile My Notifications (4), My Emergency Contacts (5),
  My Alerts. No new ERR lines: the 3 ERRs are the known 503s of AI calls without an OpenRouter key; the 4xx are the
  documented ones (plus the Organization alias Mark Notification Read 404, explained in `scripts/api_check/README.md`).
