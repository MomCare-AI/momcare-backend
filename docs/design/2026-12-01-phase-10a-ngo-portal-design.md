# Phase 10A: NGO portal, part 1 — onboarding, members, bands, applications

**Date:** 2026-12-01/02 · **Status:** In review · **Branch:** `feat/phase-10a-ngo-portal` (stacked on Phases 0–9)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 10A" (decisions D14, D15, D18, D22; builder's
call "NGO tenancy is a separate `Ngo` model with its own RLS"). **Contract:** `momcare_web/docs/ngo-portal-design.md`
and the frontend's `ngoRepository.ts`, `ngoAuth.ts`, `registerNgo.ts`, `ngo-onboarding/{types,schemas}.ts` and the
NGO rules in `platformAdminRepository.ts`. Plan: this document.

## Goal

NGOs register, are verified by the MomCare team, and run their band programme on the real API: members, service
areas, an NGO-owned band inventory lent to mothers or hospitals, band applications and field follow-up tasks —
**without ever seeing clinical data** (the contract's hard data rule: no vitals, risk, obstetric history, notes or
hospital patient lists).

## What was built

### 1. The NGO tenant (`core/ngo`, app label `ngo`)

- **`Ngo`** is the application *and* the tenant (as `Organization` is for a hospital): organisation details,
  registration/legal fields, representative, `status` (pending / under_review / verified / rejected / suspended),
  review stamp, `admin_user`, a short `band_code` for generated serials. **`User.ngo`** (FK) with a check
  constraint "organization or ngo, never both".
- **Roles** `ngo_admin`, `ngo_coordinator` (`settings.ROLE_NGO_*`, seeded by `users.0010`). Permissions
  `IsNgoMember` / `IsNgoAdmin` (no superuser bypass: a superuser has no NGO).
- **RLS on its own variable, `app.current_ngo_id`** (`rls.set_current_ngo`). `TenantAwareJWTAuthentication`
  reads an `ngo_id` claim (minted by `issue_tokens_for` for NGO users, mutually exclusive with `org_id`), sets
  only the NGO variable, resolves the user under it, and checks the NGO's status on every request (cached like a
  hospital's; `Ngo.post_save` clears it), so a suspension answers 401 `code: ngo_access_denied` on the next call.
  Login and refresh refuse a non-verified NGO's members (403 with `ngo_status`). A deactivated member is refused by
  the existing `is_active` checks.
- `NgoScopedQuerysetMixin` (`core/common/scoping.py`): transaction per request (SET LOCAL), `scope_to_ngo()`,
  **no unrestricted branch**; lookups scoped first, another NGO's id = 404.
- `/api/auth/me/` and the login `user` gain **`portal`** (`platform | hospital | ngo | patient_app`); NGO accounts
  also get `ngo_id`, `ngo_name`, `ngo_badge`. Reset links for NGO users point at the NGO portal's page
  (`/reset-password/ngo/<uid>/<token>`), invitations too.

### 2. Public application and review

- `POST /api/ngo-applications/` (public, multipart, `auth_sensitive` throttle): every wizard field, validated with
  the Phase 1 rules (org name, email P4, phone, address, registration number; the representative's ID with the
  national-ID rule **plus the CNIC pattern `XXXXX-XXXXXXX-X` when the country is PK**), province/district from the
  Phase 1 geo tables, `service_areas` (JSON array), the declaration, and documents by type
  (`registration_certificate`, `authorization_letter` required; `incorporation_certificate`,
  `renewal_certificate`, `ntn_document`, `other` optional). Files go through the Phase 6 media module (bytes
  checked, EXIF stripped, private storage) as `MediaAsset(category=ngo_document)` with no hospital and no owner,
  so only the platform bypass reaches them. One `bypass_rls()` block: a refused file refuses the application.
  Refused: the representative's email already an account (400 `email_in_use`), a live application with the same
  registration number (409). A receipt email goes to the representative.
- **Console** (`/api/platform-admin/ngos/…`, on Phase 9's `PlatformConsoleView`): List, Get, Start Review,
  Approve, Reject, Suspend, Reactivate, Verify Document, Reject Document, Request More Info, Get Document File Link.
  Rules in `core/ngo/review.py`, mirroring the frontend's `NGO_TRANSITIONS`: pending → under_review →
  verified | rejected; verified ↔ suspended; rejected final. Reject/suspend need a reason; documents are decided
  one by one only under review (reject needs a reason); **approval needs both required documents verified**;
  request-info only while pending or under review. Row locked per decision. **Approval creates the NGO admin**
  from the representative (passwordless, `requires_password_reset`) and emails the invite link; 409
  `admin_email_taken` if that address became an account meanwhile.
- **Emails, one per real change:** received, review started, more information requested, verified (badge text +
  invite link; "not a government verification"), rejected (reason), suspended (reason), reactivated.
- **PlatformAuditLog** gains target `ngo`: `ngo.start_review|approve|reject|suspend|reactivate|document_verify|
  document_reject|request_info`. The **applications inbox** merges NGO rows (`type=ngo`, groups as the frontend's
  `NGO_GROUP`: pending + under_review → pending, verified → approved); the **overview** replaces the nulls with
  `ngos` counts by status and `pending_ngo_applications`; recent applications include NGOs.
- Django admin: NGOs read-mostly (status fields read-only, no delete); band tables read-only.

### 3. Members — `/api/ngo/members/`

List (any member), Invite (admin; passwordless, invite email, 72 h single-use link), Get, Resend Invite,
Deactivate (ends every session; never your own account), Reactivate. Email and phone uniqueness are checked across
every tenant under the bypass (only the yes/no leaves).

### 4. Service areas — `/api/ngo/service-areas/`

Province (+ optional district) rows from the geo tables; add (admin), list/get (any member), remove (admin;
deactivated, kept). `services.covering_ngos()` routes band applications today and is the hook for 10B emergencies.
Her app finds NGOs with `GET /api/ngos/?admin1=&admin2=` (verified NGOs only; name, badge, website).

### 5. Band inventory — `/api/ngo/bands/` (`modules/pregnancy/bands`)

- **Ownership (D18):** `Device.organization` becomes nullable and `Device.owner_ngo` is added, with a check
  constraint "exactly one owner"; `ngo_status` holds the programme state (and must be set exactly for NGO bands);
  `ngo_batch`; `loaned_organization` (a hospital loan).
- **`monitoring_device` RLS** (monitoring 0022): own hospital **or** borrowing hospital **or** the hospital whose
  pregnancy wears it (the wearer clause, same join as the other policies) **or** the owning NGO. Every clause
  compares a tenant variable, so it stays fail-closed. Readings, risk, alerts and `DeviceEvent` keep
  hospital-only policies, so the NGO reads **battery and last sync, never a reading** — by construction.
- **Lifecycle** (the frontend's rules): in_stock →(allocate / lend)→ deployed →(recall)→ recall_pending;
  deployed | recall_pending →(return)→ returned →(restock)→ in_stock; in_stock | returned →(retire, reason)→
  retired. `offline` (no sync > 4 h, counted from the loan when it never synced) and `low_battery` (< 20 %) are
  live display states from Phase 5's status pings. Add a batch by `quantity` (serials `MCB-<code>-0001…`) or by
  explicit `serials` (globally unique, checked under the bypass). Lend to an approved hospital (picker
  `/api/ngo/hospitals/`, name + city only). Recall notifies a mother borrower. Return closes the loan, takes the
  band off any pregnancy at once (plain column writes on the band's own row) and closes its open tasks.
- **`BandEvent`** log (append-only: model guard + DB trigger), **`BandLoan`** (mother or hospital, subsidy level
  full / partial / standard — tracking only, loan date, due date, recall, return; one open loan per band).
- **Hospital side:** a borrowing hospital sees the band in `/api/devices/`, may assign it to its pregnancies, and
  cannot change its status (400; the NGO manages it). `devices.hospital_devices()` applies the policy's clauses
  in the app.

### 6. Band applications

- **Her app** (`/api/my-band-applications/`, mobile folder `Bands`): Apply for a Band **before enrolment** (D18),
  for a verified NGO covering her area; `consent: true` is required and **records her `ngo_band_programme`
  consent** (D22) via Phase 4's `record_consent`; one waiting application per NGO (409). Runs under the bypass,
  filtered on her own account (the `PatientSelfView` pattern).
- **A hospital** (`/api/band-applications/`): applies for one of its patients (scoped to its own hospital; area
  from her record, else her clinic's); her consent must be on record or confirmed now (recorded via staff). Lists
  its own (status only).
- **The NGO** (`/api/ngo/band-applications/`): list/get, eligibility notes (PATCH), approve, reject (reason),
  allocate (named band or next in stock; loan to her account, or to the hospital for a patient without an app
  account). She is notified in-app (new notification types `band_application_updated`, `band_recall_requested`).
- **Visibility:** her name, area and note are shown to the NGO only while her consent is granted, read live
  (withdrawal hides them at once; allocation is refused after a withdrawal). The application stores her consent
  row (`consent_record`), never a patient or pregnancy id.
- **Data only once enrolled:** Phase 5 pairing already requires an active pregnancy (403 `enrolment_required`) —
  verified by test. `pair_device` now also finds an NGO band on an **open loan to her own account** (narrow bypass
  lookup by serial *and* her account), assigns it to her pregnancy, after which her hospital sees it through the
  wearer clause and her windows become her hospital's readings.

### 7. Field tasks — `/api/ngo/tasks/`

`NgoTask` (band_offline, low_battery_repeated, return_due; open / in_progress / done / cancelled; due date;
assignee). `services.generate_tasks()` — beat `bands.generate_ngo_tasks` every 15 min and
`manage.py generate_ngo_tasks` — opens one task per band and kind: a lent band with no sync for > 4 h (due in 1
day), 2+ low-battery episodes in 7 days (due in 2 days; counted from Phase 5's `DeviceEvent` notices under the
sweep's bypass — only the count is used), a loan due back within 3 days (due on the due date). List (filters
status / type / assigned_to=me|unassigned|id / overdue), update (assign to an active member of the same NGO,
status, note), complete. A coordinator works unassigned tasks and their own; an admin any.

### 8. Dashboard — `GET /api/ngo/dashboard/`

Counts only: bands by live status + the frontend's `NgoBandSummary`, applications, open loans (mothers /
hospitals / due this week), tasks (open / overdue / unassigned), members, service areas; programme/beneficiary/
report figures are `null` until 10B.

## Data / migrations

| Table | RLS | Notes |
|---|---|---|
| `ngo_ngo` | `id = app.current_ngo_id` | application + tenant |
| `ngo_ngodocument`, `ngo_ngoinforequest`, `ngo_ngoservicearea` | `ngo_id = current_ngo` | documents → `MediaAsset(ngo_document)` (no org, no owner) |
| `users_user` | policy widened: `organization_id = current_org OR ngo_id = current_ngo` | + `User.ngo`, check one tenant |
| `monitoring_device` | org OR loaned org OR wearer's hospital OR owner NGO | + `owner_ngo`, `ngo_status`, `ngo_batch`, `loaned_organization`; organization nullable; two checks |
| `bands_bandapplication` | `ngo_id = current_ngo OR organization_id = current_org` | applying hospital sees its own |
| `bands_bandloan`, `bands_bandevent` (append-only trigger), `bands_ngotask` | `ngo_id = current_ngo` | |

Migrations: `ngo 0001–0002`, `users 0009–0010`, `monitoring 0021–0022`, `bands 0001–0002`, `media 0004`,
`notifications 0005`, `platform_admin 0003`. Every policy keeps the NULLIF fail-closed form and the bypass clause.

## Endpoints (Postman)

- Web `NGO Applications`: Submit NGO Application. Web `Platform Admin — NGO Applications`: the eleven requests above.
- Web `NGO — Dashboard` (Get NGO Dashboard, Get NGO Profile), `NGO — Members` (6), `NGO — Service Areas` (4),
  `NGO — Bands` (9), `NGO — Band Applications` (6), `NGO — Tasks` (4); hospital `Band Applications` (2).
- Mobile `Bands`: List NGOs in My Area, Apply for a Band, List My Band Applications. Auth Login / Me descriptions
  mention `portal` in both collections.

## Builder's calls

1. **One `Ngo` model is both the application and the tenant** (like `Organization`), not separate
   `NgoApplication` + `Ngo` tables: the frontend's `NgoApplication` *is* the NGO (statuses run on into
   verified/suspended), and two rows would need syncing.
2. **Contract over roadmap for band statuses:** stored `in_stock / deployed / recall_pending / returned / retired`
   (the frontend's lifecycle) with `offline` / `low_battery` derived live, instead of the roadmap's
   `on_loan / needs_attention / recalled`. "Needs attention" = offline + low battery + recall requested, as the
   frontend's `getBandSummary`. Two status columns on `Device` on purpose: `status` stays the clinical state (on a
   pregnancy or not), `ngo_status` the programme state.
3. **No separate decision-history table for NGOs:** `PlatformAuditLog` (target `ngo`) is the history; the
   frontend's type has no decisions list.
4. **"Request more information" is answered by email** to the support address (the applicant has no account
   until approval). A tokenised "upload more documents" link is deferred.
5. **Document decisions send no email**; Request More Info is the message the applicant reads (quota, and a
   single clear ask beats a stream of per-file emails).
6. **The representative becomes the NGO admin** (their email must not already be an account, checked at
   submission and again at approval).
7. **CNIC pattern only for Pakistan**; other countries use the Phase 1 national-ID rule. The authority/type/
   designation lists are the frontend's (Pakistan-first, with "Other").
8. **Device RLS wearer clause** (a hospital sees an NGO band its patient wears) instead of copying a custodian
   column: it needs no bookkeeping on unpair/return and uses the same join as the existing policies.
9. **Hospital loans** set `Device.loaned_organization`; the borrowing hospital can assign the band but not change
   its status. Mother loans go through an approved application only (that is where her consent is recorded).
10. **Pairing an NGO band** looks it up under a narrow bypass keyed on the serial *and* her open loan; every other
    failure keeps Phase 5's single 404 message.
11. **Consent read live, not snapshotted**: the application keeps the consent row; withdrawing hides her name,
    area and note at once and blocks allocation. A loan's holder name follows the same rule.
12. **NGO payloads are plain dicts built field by field** (`bands/api/serializers.py`), so nothing clinical can
    ride in through a model serializer; mothers' accounts are never read in an NGO session (consent checks key on
    the id; notifications read the row under the bypass).
13. **`/auth/me/` gains one key for every account (`portal`)**; `ngo_id`/`ngo_name`/`ngo_badge` only for NGO
    accounts. The Phase 4 "staff response unchanged" test now lists `portal` explicitly.
14. **Task thresholds are product numbers, not clinical ones:** offline 4 h (Phase 5's), low battery < 20 %
    (Phase 5's), "repeated" = 2 episodes in 7 days, returns flagged 3 days ahead; due in 1 / 2 days / on the due
    date.
15. **Band applications live under `modules/pregnancy/bands`** (they need `Device`); the tenant itself is core.
    The NGO tenancy tests that touch bands live there too (core must not import modules).
16. **A coordinator** runs bands, applications and tasks (only their own or unassigned tasks); only the admin
    manages members and service areas.

## Deferred / not built in this phase

- Phase 10B: emergencies and ambulances, health camps, programmes and beneficiaries, reports/CSV, coordination
  notes, NGO settings and notification preferences; routing emergencies through `covering_ngos()` (D15).
- In-portal notifications *for NGO users* (e.g. "new band application"): the `Notification` table's RLS is
  hospital-scoped; adding an NGO clause is a 10B settings item. Mothers do get in-app notifications.
- A tokenised "send more documents" flow for applicants (builder's call 4); NGO profile editing by the NGO.
- Per-NGO band models/catalogue management beyond choosing an existing `DeviceModel`.
- Frontend work (replacing `ngoRepository.ts`, `ngoAuth.ts`, `registerNgo.ts` and the console's NGO sample data).

## Clinical sources

None: this phase adds no clinical number. The 4-hour offline and 20 % battery lines are Phase 5's product
thresholds; the task numbers above are operational (builder's call 14). Thresholds elsewhere remain **not reviewed
by an obstetrician**.

## Verification

- **Tests:** 162 new (core/ngo 72: application 19, review 41, members/areas 12; bands module 90: inventory 41,
  applications 15, tasks 10, NGO tenancy 24 incl. RLS). Full suite (`--create-db`): **2603 passed, 5 skipped**
  (4 min 34 s).
- **RLS in pytest, for real:** the tenancy tests create a `NOBYPASSRLS` role inside the test transaction
  (`CREATE ROLE`/`GRANT` roll back with it), `SET LOCAL ROLE` to it and count rows: an NGO session reads **zero
  rows of every hospital-only table** (all policies on `app.current_org_id` found in `pg_policies` — patients,
  pregnancies, readings, risk, alerts, device events, staff, organisations…; the platform tier of AI summary
  templates is shared reference content, and no hospital's template is visible), sees only its own NGO rows,
  bands and members, and nothing with no variable; a hospital session sees no NGO row except the band its
  patient wears. `scripts/verify_rls.py` extended the same way: all checks pass (8 NGO tables unscoped 0 / own 1 /
  hospital 0; NGO session zero rows across all 51 hospital tables; device and user clauses).
- **API "no clinical keys":** every NGO GET endpoint walked for clinical keys (and for the patient and pregnancy
  ids) with a hospital full of clinical data; band detail after real band windows were ingested shows battery and
  last sync only.
- **Fault injection** (scratch script; protection removed → its test failed → restored → passed), 32 checked:
  NGO scoping filter; per-request NGO status check; login gate; both documents before approval; reasons; the
  transition table; documents only under review; console platform-admin only; member management admin-only; own
  account guard; consent-gated name; consent required to apply; area coverage; pairing needs *her* loan; hospital
  applies only for its own patients; band lifecycle table; retire reason; hospital cannot change an NGO band's
  status; hospital device scope; lend only to an approved hospital; task ownership; assignee scoped to the NGO;
  one open task per band and kind; a returned band leaves her pregnancy; representative email not an account;
  CNIC format; no pregnancy id in band payloads — and five **database** faults (migrations edited, test DB
  rebuilt): device policy failing open for every NGO band, device policy without the wearer clause, `users_user`
  without the NGO clause, a hospital table readable by an NGO session, an NGO table not fail-closed.
- **Running server:** `scripts/api_check/full_local.sh --show-errors` (fresh DB, `runserver`, newman, seed
  extended with an approved NGO, its admin and coordinator logins): every new request 2xx — 347 ok across both
  collections (298 before). The only ERR lines are the three documented AI 503s without an OpenRouter key; no new
  ERR lines.
- `ruff check .`, `ruff format`, `mypy momcare_platform` (706 files), `lint-imports` (2 kept),
  `makemigrations --check --dry-run`: clean.

## Ops (Railway)

No new environment variable. Deploy runs the migrations (two existing policies change: `users_user`,
`monitoring_device`); the restricted role gets the new tables through its default privileges. With beat running,
`bands.generate_ngo_tasks` runs every 15 minutes; without it, a cron `*/15 * * * * python manage.py
generate_ngo_tasks` once NGOs have bands on loan (DEPLOY.md).
