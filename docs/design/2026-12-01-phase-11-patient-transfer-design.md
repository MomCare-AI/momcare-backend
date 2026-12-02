# Phase 11: Patient transfer between hospitals

**Date:** 2026-12-02 · **Status:** In review · **Branch:** `feat/phase-11-patient-transfer` (stacked on Phases 0–10B)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 11" (decision D24; open item "frozen copy vs
time-bounded RLS grant"). Plan: this document.

## Goal

A hospital refers and transfers a mother to another hospital on the platform (D24) without breaking tenancy: her
record moves to the receiving hospital, the sending hospital keeps a read-only history of what it held up to the
transfer and nothing after it, and a live alert follows her.

## What was built

### Data (`modules/pregnancy/transfers`, app label `transfers`)

| Table | What | RLS |
|---|---|---|
| `PatientTransfer` | patient, from/to organization, from location, requested `to_location`, `final_location`, reason (choice), referral `note`, `patient_summary` (frozen identity), status requested → accepted \| declined \| cancelled → completed, requested/decided/cancelled by + names + times, decline/cancel reason, `summary` of what moved | `from_organization_id = org OR to_organization_id = org` (exactly the two hospitals) |
| `PatientTransferEvent` | append-only, one row per step: kind, side (sender / receiver / system), detail, data, actor + `actor_name` | through its transfer (the same two) |
| `TransferredPatientSnapshot` | the sender's frozen copy: `organization` = sender, `patient_ref` (a plain UUID, not a FK), name, to-hospital name, time, `data` (JSON), `reading_count` | `organization_id = org` |
| `TransferSnapshotItem` | one frozen reading + its risk result per row | `organization_id = org` (own column, no join on the big table) |

Constraints: `one_open_transfer_per_patient` (partial unique index on `patient` where status in requested /
accepted) and `transfer_between_two_hospitals` (check). The event, snapshot and item tables are append-only twice:
`AppendOnlyModel` in the ORM and the shared `momcare_refuse_change` trigger in the database (migration 0002).

Also: `Alert.ladder_started_at` (+ `Alert.escalation_clock_start`) and `AlertEvent.KIND_TRANSFERRED`; notification
types `patient_transfer_requested`, `patient_transfer_updated`, `hospital_changed` and target `patient_transfer`.

### Endpoints

Web `Patient Transfers` (hospital_admin or care_manager; scoped to the caller's hospital *as one of the two sides*
before every lookup — a third hospital gets 404, the wrong side of an action gets 404, a provider/nurse 403):

- `POST /api/patient-transfers/` — Request Patient Transfer (`patient`, `to_organization`, `reason`, optional
  `to_location`, `note`). The receiver must be approved and active (else 404, as in the hospital directory).
  409 for a second open transfer, a deactivated patient or an open emergency case.
- `GET /api/patient-transfers/` (`?direction=`), `/outgoing/`, `/incoming/` (`?status=`), `GET /{id}/` (with events).
- `POST /{id}/accept/` (receiver; optional `location`, `mrn`), `/decline/` (receiver; `reason` required),
  `/cancel/` (sender, while requested).

Web, sender's history (any hospital staff of the sender; location-scoped roles see their own branches):
`GET /api/transferred-patients/`, `/{id}/` (the frozen record), `/{id}/readings/` (paged). Rows carry
`badge: "transferred_out"`, `read_only: true`. No write verbs (405).

Mobile: `GET /api/my-hospital/` (My Profile → Get My Hospital) — her hospital and branch, `transferred_from`.

### Minimal disclosure before acceptance

The receiver sees `patient_summary` = {first_name, last_name, date_of_birth, national_id_masked (last 4), city},
frozen at the request, plus the reason and the sender's referral note — and `patient_id: null`. Her live
patient row, pregnancies, readings, risk and alerts stay invisible to it (404 through every patient endpoint;
zero rows in Postgres under the restricted role — tested both ways). The referral `note` is the one place the
sender chooses what clinical context to share, which is what a referral letter is.

### The acceptance transaction (`services.accept_transfer`)

One transaction under `bypass_rls()` — a move is cross-tenant by definition: an UPDATE must see the row under
the old tenant and pass the policy under the new one, which no single hospital session can do. The caller's
right to accept is checked first in its own scoped session, then again inside under a row lock.

1. Lock the transfer (`SELECT … FOR UPDATE`, scoped to `to_organization = caller's`), refuse unless `requested`
   (409 `already_decided`): two accepts, or accept vs cancel, serialise and exactly one wins.
2. Lock the patient; refuse if she is no longer at the sender (stale) or has an open emergency case.
3. **Uniqueness at the receiver first**: her national ID (and the receiver's MRN if given) against the receiver's
   patients → 409 `national_id_conflict` / `mrn_conflict` with a clear message; nothing moves, the transfer stays
   requested, and the refusal is written as an `accept_blocked` event in its own transaction afterwards.
4. `accepted` event; the sender's **frozen copy** written (before anything moves).
5. Future booked appointments at the sender cancelled through the appointment service (slot freed, she is told
   "cancelled: she was transferred to …"). Past ones stay with the sender.
6. Bands: a band of the sender (owned, or an NGO band lent *to the sender*) is unassigned as `returned` with an
   `unpaired` DeviceEvent on the sender — back on its shelf; an NGO band lent *to her* stays on her pregnancy
   (band loans unchanged) and its events move with her.
7. Care team cleared on every pregnancy (the sender's staff); previous team in the event data and the copy.
8. Her record moves: `Patient.location` (the receiver's chosen branch, else the requested one, else its default)
   and `Patient.organization`; MRN set to the receiver's or NULL; `secondary_provider` cleared (an entry in the
   sender's list); every denormalised table updated (below); her own notifications.
9. Live alerts re-routed (`alerts.services.reroute_for_transfer`): status open, acknowledgement cleared, tier 1,
   `ladder_started_at = now` (escalation now reads `escalation_clock_start`), `AlertEvent transferred` naming
   both hospitals, then the normal `_notify_or_climb`: tier 1 is empty (care team cleared), so the receiver's
   clinical team is told at once; the sweep later climbs on the receiver's clock to its administrator.
10. Her `User.organization` moves; she is notified (`hospital_changed`); status completed; the requester at the
    sender is notified. The AI summary is refreshed after commit.

Every step is a `PatientTransferEvent` (11 on a full acceptance) that both hospitals read on Get Transfer.
`AuditLogMiddleware` also covers `/api/patient-transfers` and `/api/transferred-patients` (each actor's own
hospital).

### Every table hanging off a patient or pregnancy, and what happens to it

| Table | On acceptance |
|---|---|
| `patients_patient` | `location` + `organization` → receiver; MRN → receiver's or NULL; secondary provider cleared |
| `patients_pregnancy` (all of hers) | follows (RLS through patient); care team cleared |
| `monitoring_vitalreading`, `monitoring_riskassessment` | follow (RLS through pregnancy → patient) |
| `alerts_alert`, `alerts_alertevent` | follow; live alerts re-routed (above) |
| `care_plans_*` (plan, weeks, versions, advice, adjustments, medications, notes) | follow (RLS through patient.organization) |
| `care_plans_plancorrection` | `organization` moved |
| `clinical_notes_monitoringsession/note`, `patientstatus` | follow (patient.organization); sender tags/labels stay the sender's |
| `analytics_patientanalytics`, `ai_aisummary` | follow; summary refreshed after commit |
| `media_mediaasset` (hers), `media_documentextraction` | `organization` moved (and the asset's `location`) |
| `labs_labreview`, `labs_labresult` | `organization` moved |
| `monitoring_databound`, `monitoring_databoundchange` (patient level) | `organization` moved — patient-level bounds carry over; the sender's organisation/location bounds stay, the receiver's apply |
| `patients_patientconsent`, `patients_patientconsentevent` | `organization` moved |
| `patients_emergencycontact` | `organization` moved |
| `symptoms_symptomreport` | `organization` moved |
| `adherence_medicationschedule/dose/missedflag`, `adherence_exerciselog` | `organization` moved |
| `guidance_patientinstruction` | `organization` moved |
| `organization_notification` | her own feed moved; staff notifications stay in their inboxes |
| `appointments_appointment` | **stay with the sender** (bookings at its sites); future ones cancelled; all in the copy |
| `monitoring_device` / `monitoring_deviceevent` | sender's band returned; an NGO band on her loan stays and its events move |
| `patients_patientjoinrequest` | stays (the sender's own decision record) |
| `bands_bandapplication`, `bands_bandloan` | unchanged (NGO links, D24) |
| `emergencies_*` | an open case blocks the transfer (409); closed cases unchanged |
| `notifications_emailoutbox` | stays (the sender's delivery log) |

`services._DENORMALISED` is the list of moved tables; `test_every_denormalised_table_of_her_record_is_decided`
walks every model with an `organization` FK that points at a patient, a pregnancy or a moved row and fails unless
it is moved or listed in `KEPT_WITH_SENDER` — a table added later cannot stay behind silently.

## Builder's calls

1. **The sender's history is a frozen copy, not a time-bounded RLS grant** (the open item). A grant would need a
   second clause on the policies of the hottest tables (readings, risk, alerts — every query, through a join to a
   grant table with a time bound), and "sees nothing after the transfer date" would then depend on every one of
   those policies comparing timestamps correctly forever (`recorded_at` vs `created_at`, backdated lab readings,
   band windows uploaded late — each a leak if the wrong column is compared), plus every *future* table needing
   the same clause. The copy keeps every live policy untouched, costs nothing on the hot path, and makes "nothing
   after" true by construction: it is written once inside the acceptance transaction under the sender's
   organization and is append-only (ORM + trigger). Cost: storage (readings are copied, one row each, paged) and
   the copy cannot be corrected — acceptable for a history.
2. **Document bytes are not in the copy** — metadata only (`file_available: false`), no signed links: the file is
   now part of the receiver's record, and a link would be live access to another tenant's storage after the
   transfer. OCR text and the AI summary are not copied either.
3. **The receiver sees a frozen identity summary before acceptance**, never her live row (name, DOB, masked
   national ID, city), plus reason and note. `patient_id` appears for the receiver only once completed.
4. **The uniqueness check runs only at acceptance, by the receiver.** Checking at request time would tell the
   sender whether another hospital already has a woman with that national ID — a cross-tenant disclosure.
5. **MRN**: the sender's number is the sender's numbering; she arrives with the receiver's MRN (optional in the
   accept body, checked for uniqueness) or none. The old MRN is kept in the copy.
6. **Appointments stay with the sender**, future ones cancelled (D24 lists the clinical record, not bookings; an
   appointment is tied to the sender's slot, staff and location). Past ones are in the copy.
7. **A live alert returns to "open" at tier 1 with a restarted clock** (`ladder_started_at`): the sender's
   clinician's acknowledgement does not mean anyone at the receiver has seen her; the original `raised_at` and
   the acknowledgement stay in the alert's history.
8. **An open emergency case blocks the transfer** (request and accept, 409): an NGO is moving her and the case's
   hospital is part of that coordination; transfer after it closes.
9. **A band lent to the sender hospital by an NGO is treated as the sender's inventory** (returned), while an NGO
   band lent to *her* stays on her.
10. **Permissions**: transfers are governance (hospital_admin, care_manager — the roles that already deactivate
    patients); a care manager can refer only patients at her branches. The history copy is readable by any of the
    sender's staff, location-scoped by the branch she was at.
11. **`accepted` is not a resting state**: acceptance and completion are one transaction, so clients see
    requested / declined / cancelled / completed; `accepted` is kept as a named step and status value.
12. **Her app**: her `User.organization` moves; an access token minted before the transfer still names the sender,
    is refused (the identity lookup no longer finds her under the sender's RLS context), and the app's normal
    refresh re-reads her organization (`RefreshView` already does). `GET /api/my-hospital/` reads her record
    directly, so it is right either way.
13. **Authors from another hospital** (found while proving "the receiver sees everything" under a restricted role):
    her record can hold notes, statuses, instructions, lab results and care-plan entries written by the sender's
    staff, whom `users_user` RLS hides from the receiver. `select_related` on a NOT NULL author is an INNER JOIN, so
    those rows silently vanished from the receiver's lists (count 1, results empty); lazy reads raised. Fixed by
    prefetching author FKs (monitoring sessions/notes/statuses, instructions, lab results, care-plan
    medications/notes) and reading them through `core/common/people.related_or_none()` in serializers (labs,
    media, consents, data-bound history, care plans, instructions): the entry is shown, the author's name is
    empty. Widening `users_user` RLS to show the sender's staff to the receiver was rejected (a staff directory
    leak, on the hottest identity table).
14. Reasons are a fixed choice list (higher_level_care, specialist_service, relocation, patient_request,
    capacity, other) plus the free-text note, so outgoing/incoming lists can be filtered and reported on.

## Deferred / not built in this phase

- **Transfer of a patient with no hospital record left behind for the sender's own reporting** (e.g. counts in
  Phase 12 analytics): the copy is the only trace; Phase 12 should read it if "patients we transferred out" is
  wanted in reports.
- **Inter-hospital messaging about a transfer** beyond the referral note and decline reason — not in the roadmap.
- **Re-attaching the sender's tags/status labels**: her notes keep tag links to the sender's tags, which the
  receiver cannot see (they simply do not show). Copying labels across tenants was not attempted.
- **Login under a NOBYPASSRLS role** — see "Found on the way".

## Found on the way (not changed: outside this phase)

Under a freshly created NOBYPASSRLS role in the test harness, `POST /api/auth/login/` answers 500:
`_tenant_access_error()` reads `user.organization` after `authenticate()`'s `bypass_rls()` block has ended, with no
organization context set, so the `organization_organization` policy hides the row (`Organization.DoesNotExist`).
If production really runs on the restricted role, sign-in should fail the same way; either production still
bypasses RLS or something not reproduced here sets the context. Worth checking on Railway before relying on RLS
there (one-line fix candidate: read the organization inside the bypass, or `select_related` it in the lookup).
The Phase 11 RLS endpoint test therefore signs her in before switching role.

## Clinical sources

No clinical number is introduced. The escalation timings reused for the re-routed alert are the existing ones
(`alerts/escalation.py`), still unreviewed by an obstetrician.

## Verification

**Tests** (`modules/pregnancy/transfers/tests/`, 28): request flow and minimal disclosure (receiver gets only
the summary, `patient_id` null, 404 on her patient/readings, no clinical keys anywhere in the payload); third
hospital / wrong side / provider / patient (404 / 404 / 403 / 403); validation (same hospital, unapproved
hospital, foreign branch, bad reason, second open transfer, deactivated patient, location-scoped care manager);
decline and cancel; the full acceptance (every moved table, the org-level bound staying, appointments, band,
care team, alert re-routed and the receiver's team told, her notification, the snapshot); the receiver reading
everything through the ordinary endpoints and the sender losing them; her app; the frozen history (a reading
after the transfer reaches the receiver, never the copy; no write verbs; location scoping); append-only in the
ORM and the database; national-ID and MRN clashes (409, transfer stays requested, `accept_blocked` recorded);
branch choice; open emergency; an NGO band lent to her stays; the partial unique index itself.
`test_transfer_rls.py` runs as a freshly created **NOBYPASSRLS role**: row counts per tenant after a transfer
plus a reading recorded after it (sender 0 live rows, its snapshot only; receiver all; bystander and unscoped 0;
transfer and events exactly the two hospitals), the receiver's view before acceptance (0 live rows), ~30
endpoints served while the connection *is* that role (receiver 200 with no dropped rows on lists; sender 404s
plus its history), and request/decline/accept under that role. `test_transfer_concurrency.py`: two accepts at
the same instant and accept against cancel, three rounds each on two real connections — exactly one wins every
time. `test_transfer_coverage.py`: the denormalised-table completeness guard; the re-routed alert climbing on the
receiver's clock to its administrator only.

**Fault injection** (each protection removed, the named test seen failing, then restored and green):
receiver given `patient_id` before acceptance; national-ID check removed; accept not limited to the receiving
side (view and service); cancel not limited to the sending side; alert not re-routed; a denormalised table
forgotten (caught by the completeness guard **and** in Postgres under the restricted role); escalation clock on
`raised_at`; care team not cleared; sender's band not returned; monitoring author joined again (receiver's list
dropped the row); instruction author read lazily (500 under RLS); requester read in the receiver's session
(decline 500 under RLS); history not location-scoped; decisions without `select_for_update` (the race test
failed). Database faults on the test database: the transfer policy and the snapshot policy made permissive
(RLS test failed each time), the partial unique index dropped (constraint test failed), and the append-only
trigger dropped on each of the three tables (immutability test failed each time) — that last injection first
*passed*, because the test's `UPDATE … SET created_at` failed on the item table for lacking the column rather
than on the trigger; the test now updates `id = id` and fails for the right reason.

**Suite and tools:** `uv run pytest -q` — 2690 passed, 5 skipped (run twice on the reused test database; an earlier run caught the race test committing an AI provider-config row through the post-commit summary refresh, so that refresh is now switched off inside the race test); `ruff check .` clean; `ruff format` on changed files; `mypy momcare_platform`
no issues (765 files); `lint-imports` 2 kept, 0 broken; `makemigrations --check` no changes;
`scripts/verify_rls.py` all checks passed (six new Phase 11 checks: a C→D transfer in the scratch database).

**Against a running server:** `scripts/api_check/full_local.sh --show-errors` (fresh database, `runserver`,
newman): every `Patient Transfers` request (Request, List, List Outgoing, Get, Cancel, List Incoming, Decline,
Accept, List / Get Transferred Patient, Readings) and mobile Get My Hospital answered 2xx; 423 ok in total. The
only ERR lines are the three AI requests answering 503 without an OpenRouter key locally (documented in
`scripts/api_check/README.md`) — no new ones.
