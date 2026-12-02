# Phase 10B: NGO portal, part 2 — emergencies, ambulances, camps, programmes, reports

**Date:** 2026-12-02 · **Status:** In review · **Branch:** `feat/phase-10b-ngo-emergencies` (stacked on Phases 0–10A)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 10B" (decisions D15, D18, D19, D22; builder's
call "SOS before or without location consent"). **Contract:** `momcare_web/docs/ngo-portal-design.md` (data
boundary, triggers, lifecycle), `ngoRepository.ts`, `ngo/types/index.ts` (`NgoDashboardSummary`) and the sidebar
(`NgoSidebar.tsx`: Beneficiaries, Programs, Reports, Messages). Plan: this document.

## Goal

The NGO side of emergencies and outreach on the real API: an NGO runs a fleet, answers emergency requests routed
to it (first to accept owns the case), runs health camps and funded programmes, and reports on its work in
de-identified aggregates — **without ever seeing clinical data**. During an open case it owns, it sees only her
location, a callback number, a coarse severity and the destination hospital, and that access ends when the case
closes.

## What was built

### 1. Ambulances and crews — `/api/ngo/ambulances/`, `/api/ngo/crew/`

`Ambulance` (registration, type bls / als / patient_transport / other, capacity, stored status available / off,
base area + address, remarks; deactivated, never deleted; registration unique among the NGO's active vehicles) and
`CrewMember` (name, role, phone, optional vehicle; a contact, not an account). **"Busy" is derived** from an open
case the vehicle is dispatched on, never stored. Deactivating a busy vehicle is refused.

### 2. Emergency cases (`modules/pregnancy/emergencies`)

- **Her SOS** — `POST /api/my-emergency/sos/` (mobile "Send SOS"), allowed before enrolment (D18). The app shows
  "this shares your location with responders"; `location_sharing_acknowledged: true` is required and is recorded on
  the case as its location-sharing basis (`sos_press`, with the time and the consent text version) — **for that
  case only**; her standing `emergency_location` consent is not changed (if she already gave it, the basis is
  `standing_consent` and the row is linked). Area: the body's, else her profile's, else her patient record's /
  clinic's. Callback: the body's, else her account's phone, else her record's. Severity: critical. With a hospital
  pregnancy it also raises an **SOS-source alert** there (`raise_source_alert`, High; D19: no risk row, no level
  change). A second press while a case is open returns that case with her newest location (200), never a second
  case (partial unique index per account and per patient). `GET /api/my-emergency/` (status, responder name,
  ambulance, ETA, whether the hospital was asked to arrange transport); `POST /api/my-emergency/cancel/`.
- **A hospital's request** — `POST /api/emergencies/` ("Request Ambulance for Patient"), any hospital staff, her
  record scoped to the hospital (and to a clinician's locations); optional `alert` (must be hers). Her location
  goes out only with her `emergency_location` consent on record, or `consent_confirmed: true` (recorded via staff,
  D22). Severity urgent / critical is the clinician's choice. One open case per patient (409 with `case_id`).
- **A top-tier alert suggests, never dispatches**: the alert list/detail gain `ambulance_suggested` (live, High, at
  the top tier of the ladder, no open case) — one `Exists` subquery for the page.
- **Routing (D15)**: one `EmergencyOffer` per verified NGO whose service area covers her district
  (`ngo.services.covering_ngos`), members told in the portal (`emergency_requested`). **First accept wins**: one
  conditional `UPDATE … WHERE status = 'requested'` — Postgres re-checks the condition on the row after a concurrent
  writer commits, so exactly one accept changes it; the loser gets 409 `already_accepted`. The `one_live_grant_per_case`
  unique index is a database backstop (the fault-injected read-then-write version died on it). The other NGOs' view
  closes by the case policy (a non-owner sees only *requested* cases), with nothing to clean up. Decline hides it
  for that NGO; when every offer is declined — or no NGO covers her area — the hospital is told at once.
- **No acceptance in time** — `manage.py escalate_unaccepted_emergencies` / beat `emergencies.escalate_unaccepted`
  (every minute): after `MOMCARE_EMERGENCY_ACCEPT_MINUTES` (default 10) the hospital's admins and her care team are
  told to arrange transport (`emergency_unaccepted`), once; with no hospital (pre-enrolment SOS) she is told to call
  her local emergency number. The case stays open: an NGO may still accept.
- **Lifecycle** (contract): requested → accepted → dispatched (an available vehicle of this NGO, optional ETA) →
  en_route → arrived → handed_to_hospital → closed (NGO; or the hospital after the handover; or the NGO straight
  after arriving with an outcome note such as "treated at the scene"), plus cancelled (her, the hospital or the
  owning NGO; hospital and NGO must give a reason). Strictly in order. ETA updates before arrival. The owner may
  set the **destination hospital** (an approved one); for an SOS from a woman with no hospital, the receiving
  hospital becomes the case's hospital. `EmergencyEvent` is append-only (model guard + DB trigger), with
  response-time metrics on every payload (seconds to accept / dispatch / arrive / hand over).
- **Time-limited access grant** — `EmergencyAccessGrant` created on accept, revoked on close or cancel, and capped
  by `expires_at` (`MOMCARE_EMERGENCY_GRANT_MAX_HOURS`, default 12). Her location and callback number live in their
  own table, `EmergencyContact`, whose **RLS admits an NGO session only through an active grant** (not revoked, not
  expired); `ngo_case_payload` checks the same grant in Python. Both layers are tested, and the access ending at
  close is tested at both layers.
- **Payloads** are built field by field (`emergencies/api/serializers.py`): the NGO view never carries her name,
  a patient / pregnancy / alert id, a reading, a risk level or a note (walked for clinical keys and for her name
  and ids in a test). The hospital view adds its own patient, the alert, the responder's name and every step.

### 3. Health camps (MC-052) — `/api/ngo/camps/`, her app `/api/health-camps/`

Schedule (title, description, services, start/end — at most 14 days —, area + address + optional lat/lng,
resources, expected attendance, coordinators from the NGO's own active members, optional programme), edit while
scheduled, complete (actual attendance, once started), cancel (reason). Her app ("List Nearby Camps", allowed before
enrolment): upcoming scheduled camps of **verified** NGOs, by distance (`latitude`/`longitude`/`radius_km`, default
50 km, haversine after a bounding box) or by area (her district plus province-wide camps; default her profile's
area) — title, times, place, services and the NGO's name, badge and phone only.

### 4. Programmes and beneficiaries — `/api/ngo/programmes/`, `/api/ngo/beneficiaries/`

`Programme` (name unique while active, funder, dates, targets for beneficiaries / bands / camps; admin writes,
close) with live progress. `Beneficiary` = a mother enrolled from her **approved band application** of this NGO
(where her `ngo_band_programme` consent was recorded): name, area, eligibility (eligible / under_review /
not_eligible) + notes, the band she holds (serial of the open loan). Her name, area and band are shown **only while
her consent is granted** (read live; enrolment refused after a withdrawal). Exit keeps the row.

### 5. Reports — `/api/ngo/reports/`, `/api/ngo/reports/export/` (CSV)

For one NGO and a period (default last 30 days, at most 366): bands (snapshot: available / deployed / offline /
low battery / recall pending / returned / faulty-or-retired, offline rate, lent in period), applications, camps and
attendance, emergencies (received, declined, accepted, handed over, closed, cancelled, open, by source, by district,
median/mean minutes to accept / arrive / hand over), programmes and beneficiaries. **Small-cell suppression**:
counts of 1–4 people are "<5"; response times only over 5+ cases. CSV `section,metric,value`, attachment,
spreadsheet-formula guard. No name, phone, account, case, band or application id anywhere (tested).

### 6. Coordination notes — `/api/ngo/coordination-notes/`, `/api/coordination-notes/`

About exactly one emergency case (owned by the NGO, with a hospital) or one **band loan to a hospital**; both sides
read the same list; append-only; the other side is told (`coordination_note_added`). RLS admits exactly the two
tenants on the row. Loans to a mother are refused (her hospital is not the NGO's business).

### 7. NGO settings and notifications

`GET /api/ngo/settings/` (profile, the member's preferences, members summary + `/api/ngo/members/` link);
`PATCH /api/ngo/profile/` (admin; email, phone, website, address only — the verified identity changes only through
the platform team). **NGO members get notifications**: `Notification.ngo` + the policy widened to
`organization_id = org OR ngo_id = ngo` (notifications 0007), the in-app channel stamps the member's NGO, and
`/api/ngo/notifications/` (list, unread count, mark read, mark all). Preferences (Phase 7's
`NotificationPreference`) gain `muted_in_app_types`, limited to `MUTABLE_IN_APP_TYPES` (coordination notes, new band
applications — the latter now notifies the NGO, deferred from 10A); emergencies can never be muted.

### 8. Dashboard

`GET /api/ngo/dashboard/` replaces 10A's `phase_10b` nulls: emergencies {incoming, open}, ambulances {available,
busy, off}, upcoming camps, active programmes and beneficiaries, and `summary` = the frontend's
`NgoDashboardSummary` (active_programs, registered_beneficiaries, reports_available, unread_messages).

## Data / migrations

| Table | RLS (fail-closed NULLIF on each variable, + bypass) |
|---|---|
| `emergencies_ambulance`, `_crewmember`, `_emergencyoffer` | `ngo_id = ngo` |
| `emergencies_emergencycase` | `organization_id = org` OR `owner_ngo_id = ngo` OR (`status = 'requested'` AND an undeclined offer for `ngo`) |
| `emergencies_emergencycontact` | its case's hospital OR an **active grant** of `ngo` (`revoked_at IS NULL AND expires_at > now()`) |
| `emergencies_emergencyaccessgrant` | `ngo_id = ngo` OR its case's hospital (which revokes it on a hospital cancel) |
| `emergencies_emergencyevent` (append-only trigger) | its case is visible (the subquery runs under the case policy) |
| `emergencies_coordinationnote` (append-only trigger) | `ngo_id = ngo` OR `organization_id = org` |
| `outreach_healthcamp`, `_healthcampcoordinator`, `_programme`, `_beneficiary` | `ngo_id = ngo` |
| `organization_notification` (changed) | `organization_id = org` OR `ngo_id = ngo` |

Migrations: `emergencies 0001–0002`, `outreach 0001–0002`, `notifications 0006–0007`. Constraints: one open case per
account and per patient; an accepted case has an owner; one live grant per case; one offer per case and NGO; one
note subject; camp ends after it starts; one active enrolment per programme and application.

## Endpoints (Postman)

- Web `NGO — Emergencies` (15), `NGO — Ambulances` (10), `NGO — Health Camps` (6), `NGO — Programmes` (5),
  `NGO — Beneficiaries` (5), `NGO — Reports` (2), `NGO — Settings` (4), `NGO — Notifications` (4); hospital
  `Emergencies` (8: Request Ambulance for Patient, List / Get Emergency Case, List / Add Coordination Note,
  Add Band Coordination Note, Close / Cancel Emergency Case). Alerts → List Alerts and NGO — Dashboard → Get NGO
  Dashboard descriptions updated.
- Mobile `Emergency` (Send SOS, Get My Emergency, Cancel My SOS), `Health Camps` (List Nearby Camps).
- The hospital `Emergencies` and mobile `Emergency` / `Health Camps` folders sit before the Sessions folders (which
  sign their accounts out during an API check run).

## Builder's calls

1. **SOS consent is per case, never standing** (the roadmap's builder's call): the case records the basis
   (`sos_press` / `standing_consent` / `staff_confirmed`), time and text version; her `PatientConsent` row is not
   touched by an SOS. A hospital request needs the standing consent or staff confirmation (recorded via staff).
2. **Her location lives in its own table** (`EmergencyContact`) so the access grant is enforced by RLS, not only by
   a serializer; the payload builder checks the same grant (defence in depth, both tested).
3. **The grant also expires** (`MOMCARE_EMERGENCY_GRANT_MAX_HOURS`, 12) so a case left open by mistake does not keep
   sharing her location.
4. **"Others' view closes" by policy, not by bookkeeping**: a non-owner NGO sees a case only while it is
   *requested*; accepting needs no write to other NGOs' rows. Declines are per NGO; when all decline, or no NGO
   covers her area, the hospital hears at once rather than after the timer.
5. **The case stays open after the D15 hand-off**: the hospital is told to arrange transport, but a late NGO may
   still accept (a second chance beats a closed door); the hospital cancels it when it arranged transport itself.
6. **No address of hers is invented**: area falls back body → profile → record → clinic; with none, the case is
   still created (an emergency is never refused for a missing district), routed to nobody and handed to her
   hospital at once (or she is told to call her local emergency number).
7. **What the NGO may see before accepting**: area, coarse severity, timings and the destination hospital — enough
   to decide, nothing about her. No name is ever shown to an NGO, even after accepting (the contract's list is
   location, callback number, severity, destination); the crew identifies her by the callback number.
8. **Location includes a free-text address** (house / landmark) next to lat/lng: without GPS it is the only way to
   find her. It is under the same grant.
9. **Ambulance "busy" is derived** from open cases (dispatched / en route / arrived), so a hospital or her cancel
   never has to write an NGO's row and a vehicle can never stick as busy.
10. **Strict step order** (no skipping en_route): each step is a response-time stamp; closing right after
    arriving needs an outcome note.
11. **Who may close**: the owning NGO (after arrival with a note, or after handover) and the hospital (after
    handover). **Who may cancel**: her, the hospital (reason), the owning NGO (reason).
12. **A pre-enrolment SOS gets a hospital when the NGO names the destination**; that hospital then reads the case
    and its notes. A destination is picked from approved hospitals only.
13. **NGO notifications are in-app only** (portal polls); no NGO email. Emergencies raise an SOS-source High alert
    at her hospital, which follows the Phase 7 email rules; a separate NGO email channel is deferred (shared Resend
    quota, P1).
14. **Mutable notification types are a short allow-list** (coordination notes, new band applications); emergencies
    and alerts are never mutable (400).
15. **Report suppression**: counts of 1–4 people shown as "<5" (zero is shown — it describes nobody); band counts
    are equipment and are not suppressed; response-time median/mean only over 5+ cases. Reports cover one NGO's own
    work; the period is capped at 366 days.
16. **Beneficiaries come only from an approved band application of the same NGO** (where her consent was
    recorded); name, area and band follow her consent live, like 10A's applications.
17. **Coordination notes only for hospital band loans**, never a mother's loan; and only once a case has both an
    owner NGO and a hospital.
18. **`reports_available`** (the contract's dashboard figure) = calendar months since the NGO was verified (one
    monthly report each); `unread_messages` = unread coordination-note notifications (the contract's "Messages").
19. **Contract differences** (the frontend has no emergency/ambulance/camp/programme types yet): paths and fields
    here are the backend's; statuses follow `docs/ngo-portal-design.md` exactly; the dashboard summary is snake case
    of `NgoDashboardSummary`. "Programs" in the frontend's sidebar = `programmes` here.
20. **Concurrency test without flushing the shared test database**: it commits its own minimal rows outside the test
    transaction and deletes exactly those afterwards (a `transaction=True` test flushes the reused test database and
    took the migration-seeded geo and role rows with it — tried, and reverted).
21. **The 10-minute acceptance window and 12-hour grant cap are product numbers**, not clinical ones (settings, to
    confirm with the NGOs).

## Deferred / not built in this phase

- **Live ambulance tracking** (GPS of the vehicle) and push/SMS to her or the crew (D12: no push or SMS); her app
  polls `GET /api/my-emergency/`.
- **Email to NGO members** for new emergency requests (builder's call 13).
- **Location-scoped visibility of emergency cases inside a hospital** (any staff of the hospital sees its cases;
  requesting is location-scoped through the patient lookup).
- **Camp attendance per mother** (sign-in at a camp) and camp reminders in her app: only counts are kept.
- **Programme-level eligibility rules and budgets** (billing is out, D2); **donor-facing shared reports** (the NGO
  exports CSV and shares it itself).
- **Frontend work**: replacing the NGO portal's dummy data for these pages, the SOS screen and the camps list.

## Clinical sources

None: this phase adds no clinical number. Severity is the clinician's coarse choice (urgent / critical) or
critical for her SOS; the 10-minute acceptance window, the 12-hour grant cap and the "<5" suppression threshold are
operational/privacy numbers stated above. Thresholds elsewhere remain **not reviewed by an obstetrician**.

## Verification

- **Tests:** 59 new (emergencies 48: cases/routing/lifecycle/hand-off/hospital 29, fleet/notes/notifications/settings
  10, RLS + concurrency + enforced-RLS flow 9; outreach 11). Full suite (`--create-db`): **2662 passed, 5 skipped**
  (4 min 48 s).
- **First accept wins under concurrency**: two NGOs accept the same request on two real connections, released by a
  barrier, five rounds — exactly one wins each time, one grant, one accepted event (`test_first_accept_wins_under_concurrency`).
- **Access ends at close, in Postgres**: a NOBYPASSRLS role created inside the test transaction sees her contact
  row with the owner NGO's active grant (1), not for the other NGO (0), not after close (0), not after expiry (0),
  not with no variable (0); the hospital always (its own case). Plus routing visibility, fleet/outreach/note/
  notification scoping, append-only triggers and fail-closed policy text. One more test runs the whole flow (SOS,
  accept, dispatch … close, notes, dashboard, reports, settings, a camp she finds, a programme) **as that role**
  (`SET LOCAL ROLE`), so the real request path meets the policies.
- **Reports contain no identifiers**: JSON and CSV checked for names, phone, email, case / beneficiary / application
  / account ids and the ambulance registration; suppression tested both ways.
- **Fault injection** (scratch script; protection removed → its test failed → restored → passed), 35 application
  faults: NGO case scoping; grant must be unrevoked; grant must be unexpired; close revokes; cancel revokes; the
  conditional UPDATE (replaced by read-then-write with a pause: double accept, the grant index refused the second);
  accept needs an undeclined offer; SOS acknowledgement; hospital request consent; hospital patient scoping;
  hospital case scoping; routing by service area; escalation window; escalation once; ambulance busy; dispatch only
  own ambulance; no patient identity in the NGO payload; NGO note only on its own case; hospital note only on its
  own case; notes only on hospital loans; fleet scoping; emergencies not mutable; mutes honoured; NGO feed scoping;
  profile edit admin-only; programme writes admin-only; beneficiary name consent-gated; enrolment needs consent;
  small-cell suppression; response times need 5 cases; camp coordinators from own NGO; nearby camps verified NGOs
  only; camp scoping; SOS raises an SOS alert; suggestion only at the top tier — and four **database** faults
  (migrations edited, test DB rebuilt): contact policy without the revoked/expiry condition; case policy without
  `status = 'requested'` (others' view not closing); coordination-note policy open to any NGO; notification policy
  open to any NGO. All caught.
- **`scripts/verify_rls.py`** extended (three cases in three states, fleet, camps, programmes, a note, an NGO
  member's notification): all checks pass, including "an NGO session reads zero rows of all 50 hospital tables"
  (51 before: `organization_notification` now carries the NGO clause and is checked on its own).
- **Running server:** `scripts/api_check/full_local.sh --show-errors` (fresh DB, `runserver`, newman, seed extended):
  **411 ok** across both collections (347 after 10A); every one of the 64 new requests 2xx. The only ERR lines are
  the three documented AI 503s without an OpenRouter key; no new ERR or 4xx lines (Send Request to Hospital's 400
  "complete your profile" follows the pre-existing Update My Profile 400).
- `ruff check .`, `ruff format` (changed files), `mypy momcare_platform`, `lint-imports` (2 kept),
  `makemigrations --check --dry-run`: clean.

## Ops (Railway)

Two optional variables (`DJANGO_MOMCARE_EMERGENCY_ACCEPT_MINUTES`, default 10; `DJANGO_MOMCARE_EMERGENCY_GRANT_MAX_HOURS`,
default 12). Until a `beat` service exists, add a cron `*/5 * * * * python manage.py escalate_unaccepted_emergencies`
(variables referencing `web`), like `escalate_alerts`; requests nobody covers or everybody declines go to the
hospital at once regardless. Deploy runs the migrations (one existing policy changes: `organization_notification`);
the restricted role gets the new tables through its default privileges. Run `scripts/verify_rls.py` after migrate.
