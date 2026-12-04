# Phase 23: Admin -- plans and billing, AI cost dashboard, security centre, bulk onboarding, compliance exports

**Date:** 2026-12-04 · **Status:** In review · **Branch:** `feat/phase-23-admin` (stacked on
`feat/phase-22-ngo-operations`)
**Master design:** `2026-12-03-phases-16-23-design.md` §0–§4 (X6 feature switches, X11 metering, X12 provider interfaces,
X13 the tenancy checklist, **X14 billing never touches clinical safety**, 4.1 the new tables' tenancy), §5 (A1 plans,
billing and usage; A3 AI cost dashboard; A6 security centre; A7 bulk onboarding; A8 compliance and retention), §6 "Phase
23", §7, §8, §9. Roadmap tracker row 23. Plan: this document. This is the last phase of the expansion.

## Goal

Give the platform team what it needs to run MomCare as a service -- what each hospital is on, what it used and owes,
what AI costs, who is trying to get in, from where the console may be used, and what is kept for how long -- and give a
hospital administrator a way to bring a whole staff list or patient register in at once without bypassing a single rule.
All five items were built, and both cut lines (the IP allow-list with editable retention, and opening two-factor sign-in
to hospital and NGO administrators) were built too.

Two rules hold everywhere: **billing never limits clinical care** (X14; tested by running readings, alerts and the
patient record through a past-due and a cancelled subscription far over every limit), and **the console never returns
clinical or personal data** on these screens (tested by key and value absence).

## What was built

### 1. Plans, subscriptions, usage and invoices (A1) -- `core/billing` (label `billing`)
- **`Plan`** (platform catalogue, no RLS): code, name, monthly price, currency (PKR default, USD), `included` (soft
  limits per usage counter), `unit_prices` (per unit above the included amount), `feature_keys` (the switchable
  features it is sold with -- a record, see builder's call 4), trial days, active. Retired, never deleted.
- **`Subscription`** (one per hospital, RLS): plan, status trialing / active / past_due / cancelled (a trial must have
  an end -- CHECK; a new trial with none gets the plan's `trial_days`), current period, billing email, console notes.
- **Usage is derived** (`usage.py`) for a UTC calendar month from the source rows: active pregnancies (open at any
  moment of the month), readings received (by source), AI calls with the provider's **reported** cost (null when none,
  never estimated), emails the outbox sent, stored megabytes and active staff seats (both snapshots, said so). One
  grouped query per counter for any number of hospitals (tested: the usage page costs the same queries for 1 or 3).
- **`Invoice`** (RLS): a draft is a live preview; **issuing freezes** the usage, the plan's prices and the lines
  (`plan` line + one line per priced counter above its included amount) and the subtotal, numbers it `MC-YYYY-NNNNN`
  under a transaction advisory lock (unique constraint as the backstop), sets the due date (default +14 days) and tells
  the hospital's administrators (in-app `invoice_issued`). Only a draft of a month that has **ended**, and not inside
  the hospital's trial, can be issued. One live invoice per hospital per month (partial unique index; a voided one can
  be replaced). Issued invoices carry their number, subtotal and issue time (CHECK). Mark-paid by hand (reference,
  date not in the future nor before the invoice); void a draft or an issued one with a reason (a paid one stays).
- **PDF**: rebuilt from the frozen lines through `core/common/pdf.py` ("not a tax invoice" said on it), stored through
  `store_generated` (`MediaAsset(category=invoice)`, expires with the `report_exports` retention), reused while it
  exists and shows the current status, leaving only by a 5-minute signed link.
- **`payments.py`**: the `PaymentProvider` protocol and the honest default `NoPaymentProvider` (`takes_payments:
  false`, raises if asked). No gateway.
- Every write audited (`plan.created|updated`, `subscription.created|updated` on the hospital, `invoice.drafted|issued
  |marked_paid|voided`).
- Console: `GET|POST /api/platform-admin/plans/`, `GET|PATCH …/plans/{id}/`, `GET|PUT
  …/hospitals/{id}/subscription/` (with this month's usage against the plan and the plan-vs-switches comparison),
  `GET …/usage/?month=&organization=`, `GET|POST …/invoices/`, `GET …/invoices/{id}/`, `POST …/{id}/issue|mark-paid|
  void/`, `GET …/{id}/file-link/`. Hospital (hospital_admin): `GET /api/organization/me/subscription/` (no console
  notes), `GET /api/organization/me/invoices/` (+ `{id}/`, `{id}/file-link/`; never a draft).

### 2. AI cost and usage dashboard (A3) -- `platform_admin/dashboards.py`
`GET /api/platform-admin/ai-usage/?from=&to=&organization=<id>|platform&feature=&model=&group_by=day|organization|
feature|model`: totals and groups of calls, failures, prompt / completion / total tokens, **cost summed only where the
provider reported it** with `calls_with_cost` / `calls_without_cost` beside it (null, never 0, when nothing was
reported), p50 / p90 latency (`percentile_cont`). At most 366 UTC days, default 30. Three queries whatever the volume
(tested). No prompt, answer or address (tested).

### 3. Security centre and the admin IP allow-list (A6)
- **`GET /api/platform-admin/security/overview/`**: the last 30 UTC days of failed sign-ins, lockouts, refused
  two-factor codes, refresh replays and IP refusals per day; the ten accounts most targeted (**id, name, role,
  hospital / NGO -- never the address**); attempts at addresses with no account as counts (events, distinct hashes);
  active sessions by portal and web/mobile; two-factor enrolment by role (active accounts, enrolled, enrolment open) and
  the `MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED` value; the allow-list's state. A fixed number of queries (tested).
- **`GET …/security/auth-events/?kind=&user=&from=&to=`**: the raw events (kind, account id, role, portal, client,
  network prefix, reason code) -- never the email hash.
- **`PlatformAdminIpRule`** (platform-only RLS; switched off, never deleted; at most 50): **enforced only while a rule
  is active**, at three doors -- a platform admin's sign-in (password and two-factor steps, before any token), every
  console request (`IsPlatformAdmin`, so a token taken elsewhere is useless) and every `/admin/` request (signed in or
  not) -- each refusal 403 `ip_not_allowed` and an `ip_refused` sign-in event. Hospital, NGO and app accounts are never
  affected. The address is the one DRF trusts after `NUM_PROXIES`; an unreadable one is outside every rule.
- **Safe rollout**: the table starts empty (no enforcement); creating or changing a rule that would leave the caller's
  own address outside the active rules answers 409 `confirm_lockout_required` (with `your_address`) unless
  `confirm_lockout: true`; every answer carries `status` (`enforced`, `active_rules`, `break_glass`, `your_address`,
  `you_are_allowed`); **break-glass** `DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED=true` (a Railway variable,
  no database access needed) switches enforcement off whatever the table says. Audited (`ip_rule.created|updated`,
  with `confirmed_lockout`).
- **Two-factor for hospital and NGO administrators** (opt-in; the A6 cut line, built): enrolment (`/api/auth/mfa/…`)
  is open to `platform_admin`, `hospital_admin` and `ngo_admin` (`CanEnrolMfa`, `mfa.ENROLMENT_ROLES`); an enrolled
  account needs its code at every sign-in, as for platform admins since Phase 9. `MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`
  still binds platform admins only (a hospital administrator may switch it off again). Enabling / disabling is now an
  `AuthEvent` (`mfa_enabled`, `mfa_disabled`) for every role; a platform admin's change is still also in the platform
  audit log, a hospital administrator's is not (it is not a platform-team action).

### 4. Bulk onboarding by CSV (A7) -- `core/bulk_import` (label `bulk_import`, feature `bulk_import`)
- `GET /api/bulk-imports/templates/` (columns described, limits) and `…/templates/{staff|patients}/` (the CSV header).
- `POST /api/bulk-imports/` (multipart `kind` + `file`; UTF-8 with an optional BOM, ≤ 1 MB, ≤ 200 rows, known columns
  only, required columns present; an unreadable file is refused before anything is stored) → **always a dry run**
  (202): every row validated by the **single endpoint's own serializer** -- staff: `StaffOnboardSerializer` (platform-
  wide email/phone probes, the role list, locations from the hospital, a non-admin cannot add an admin); patients:
  `PatientCreateSerializer` (D20 first-visit labs while strict, per-hospital MRN / national-ID probes, structured
  address, the care team's hospital, role and capacity) -- plus duplicates **within the file** (email / phone; MRN /
  national id), which the database probes cannot see. **No service is called** (tested with the services patched to
  fail): nothing is created, no email leaves, no AI is called.
- `POST /api/bulk-imports/{id}/run/` → only for a dry run with **no** error; the stored file's SHA-256 is checked again
  (409 `file_changed`), its 24-hour expiry too (409 `file_expired`); each row is validated again and created in its own
  savepoint through `onboard_staff` (+ the invitation email after the savepoint, `email_status` per row) or
  `onboard_patient(schedule_summary=False)`; a row that became invalid since the dry run is reported and the rest
  still imported (`completed_with_errors`); an unexpected error fails that row only (logged, no values). The
  administrator is told (in-app `import_completed`).
- **AI work deferred** (found while testing, see builder's call 20): a new patient's first-visit reading is scored and
  alerts at once, but its AI summary and weekly care plan are left to the `ai-sweeps` cron (`ai_work_deferred()`).
- `GET /api/bulk-imports/`, `…/{id}/`, `…/{id}/report/` (CSV: row, status, column, message, email status). **The report
  never holds a value from the file**: row numbers, columns and messages only, and a message that would repeat a cell
  is replaced by a generic one (tested on names, emails, national ids, MRNs, formula text).
- The file is a private `MediaAsset(category=bulk_import)` expiring after 24 hours (`cleanup_media`).

### 5. Compliance exports and retention (A8)
- Hospital (through `POST /api/reports/exports/`, hospital_admin only like the patient list): **`audit_log`** -- the
  hospital's access log for a period (≤ 366 days), CSV only, whole hospital (a log has no branch), at most 50,000 rows
  (the file says when it was cut); **`consent_report`** -- every patient in reach with her current answer per purpose
  (with its date) or `never asked`, her enrolment consent date, and the counts per purpose (CSV or PDF).
- Console: `GET /api/platform-admin/activity/export/` (the activity list's filters → a formula-safe CSV of
  `PlatformAuditLog` behind a signed link, ≤ 50,000 rows, the export itself audited `activity.exported`);
  `GET …/compliance/consents/?organization=` (counts by purpose and status only).
- **Retention** (`core/common/retention.py`, the one catalogue and the only reader): every data class with its rule --
  fixed (clinical records never deleted, audit logs / consents / AI usage kept, unsaved uploads 24 h, bulk files 24 h,
  email bodies cleared) or operational (read notifications 30–3650 d, sign-in events 30–730 d, ambulance fixes 7–365 d,
  generated files 1–168 h for report exports / invoices / compliance exports, printouts and her data export, deleted
  documents' bytes 1–90 d). `GET /api/platform-admin/retention/`, `PUT …/retention/{key}/` (`value` inside the bounds
  or `null` = back to the environment's value; reason required; audited `retention.changed|reset`). `RetentionSetting`
  (no RLS: platform numbers). **Every prune command, the media cleanup and every generated file read the effective
  value** (`prune_notifications`, `prune_auth_events` + its beat task, `prune_ambulance_positions`, `cleanup_media`'s
  grace, report exports, printouts, her data export, invoices, compliance exports).

### 6. Everything else the phase touched (design §8)
- Notification types `invoice_issued`, `import_completed`; media categories `bulk_import`, `invoice`,
  `compliance_export` (downloaded as attachments); report kinds `audit_log`, `consent_report`; audit targets `plan`,
  `invoice`, `ip_rule`, `retention`; `AuthEvent` kinds `mfa_enabled`, `mfa_disabled`; switchable feature
  `bulk_import` (gate test added).
- `safe_cell` moved to `core/common/csvsafe.py` (core and modules share one CSV-injection rule).
- Transfer: no new table names a patient (`Invoice`, `Subscription`, `ImportJob` are the hospital's own); the coverage
  test is unaffected. Her data export: no her-facing table.
- `scripts/verify_rls.py`, `seed_api_check`, the API-check runner's role map, `chain_ids.py`, the web Postman
  collection, CLAUDE.md, DEPLOY.md, the roadmap tracker (rows 16–23) and the completion report.

## Data model and tenancy

```
Plan                         → none (platform catalogue, no RLS)
Subscription, Invoice        → organization (RLS fail-closed; console through the bypass)
ImportJob                    → organization
PlatformAdminIpRule          → PLATFORM-ONLY RLS (bypass only)
RetentionSetting             → none (platform numbers, no RLS)
```
Migrations: `billing.0001`, `bulk_import.0001`, `platform_admin.0006` (with their RLS), `media.0010`,
`notifications.0015`, `reports.0006`, `users.0014` (choice lists only). Settings read through scalar subqueries
(Phase 13). An NGO session reads zero rows of the three tenant tables (checked).

## Endpoints

| Who | Endpoint |
|---|---|
| Platform admin | `GET|POST /api/platform-admin/plans/`, `GET|PATCH …/plans/{id}/`; `GET|PUT …/hospitals/{id}/subscription/`; `GET …/usage/`; `GET|POST …/invoices/`, `GET …/invoices/{id}/`, `POST …/{id}/issue|mark-paid|void/`, `GET …/{id}/file-link/`; `GET …/ai-usage/`; `GET …/security/overview/`, `GET …/security/auth-events/`, `GET|POST …/security/ip-rules/`, `GET|PATCH …/security/ip-rules/{id}/`; `GET …/activity/export/`; `GET …/compliance/consents/`; `GET …/retention/`, `PUT …/retention/{key}/` |
| Hospital admin | `GET /api/organization/me/subscription/`, `GET /api/organization/me/invoices/` (+ `{id}/`, `{id}/file-link/`); `GET /api/bulk-imports/templates/` (+ `{kind}/`), `GET|POST /api/bulk-imports/`, `GET …/{id}/`, `POST …/{id}/run/`, `GET …/{id}/report/`; `POST /api/reports/exports/` with `audit_log` / `consent_report` |
| Hospital and NGO admins | `/api/auth/mfa/…` (enrolment now open to them) |

Postman (web): `Platform Admin — Plans & Billing` (14), `Platform Admin — AI Usage` (3), `Platform Admin — Security`
(6), `Platform Admin — Compliance` (5), `Bulk Onboarding` (8, placed before `Sessions`, which signs the administrator
out), `Organization` (+4 billing requests), `Reports` (+2 exports). The orchestrator's folder name `Bulk Onboarding`
was used (the master design said `Bulk Imports`). No mobile endpoint.

## Builder's calls

1. **Billing is never enforced** (X14): no automatic status change, no limit check anywhere in a request path; the
   subscription payload says so (`enforcement`). Tested on readings, alerts and the patient record with a past-due and
   a cancelled subscription over every limit and an invoice 60 days overdue.
2. **Usage months are UTC calendar months** (the console's existing "UTC day" rule): an invoice reads the same whoever
   opens it.
3. **"Active pregnancies" = open at any moment of the month** (begun before its end; active, or ended on/after its
   first day by discharge or outcome date). Readings count by `created_at` (when the platform received them), so a
   backdated reading is billed in the month it arrived. Storage and seats are snapshots (said in the payload).
4. **A plan's `feature_keys` is a record, never applied** (design §9.5 left it open): switching stays the per-feature,
   audited console action with its reason; the subscription view shows `in_plan`, `switched_on_outside_plan` and
   `in_plan_but_switched_off`. Locked safety features are refused in a plan (they are in every plan).
5. **AI cost is shown, never priced**: it is in US dollars as the provider reported it; marking it up in PKR would be
   an estimate of an exchange rate. A plan can price `ai_calls` instead.
6. **No invoice during a trial; no issue before the month ends** (409 `in_trial`, `period_not_ended`): an issued
   invoice must not undercount a month still running.
7. **A paid invoice cannot be voided** (a refund is outside the platform; the record of the payment must not vanish).
8. **The invoice PDF is rebuilt from the frozen lines** and expires like every generated file (the record is the row,
   not a stored PDF); "No tax is calculated by MomCare; this is not a tax invoice" is printed on it (FBR e-invoicing
   is out of scope, design A1).
9. **Invoice numbers `MC-YYYY-NNNNN`** per calendar year under a transaction-scoped advisory lock.
10. **The security centre never shows an email address or an email hash**; the most-targeted list names accounts by
    id, name, role and tenant (the Users screen, which shows the address, is one click away). Attempts at unknown
    addresses are counts.
11. **The IP allow-list covers platform admins only, at three doors** (sign-in, every console request, `/admin/`
    for anyone); `/admin/` is closed to the whole network while enforced (it is platform staff only), including its
    login page.
12. **A console refusal's sign-in event is written by the middleware after the response**: DRF rolls the request's
    transaction back when a permission refuses (found by the test), which took the event with it.
13. **Confirm-lockout compares the caller's address with the active rules after the change** (create and update
    alike); deactivating rules (never deleting) keeps the history in one place with the audit log. At most 50 rules;
    host bits must be zero (`10.0.0.5/24` is refused, so a rule means what it says).
14. **Two-factor opened to hospital and NGO administrators** (the A6 cut line, small enough to build): opt-in; the
    platform requirement switch still binds platform admins only. Clinicians are not offered it yet (design A6 named
    the two administrator roles only).
15. **Bulk import is all-or-nothing at the dry run**: a file with any error cannot be run. A partial import would
    leave the corrected file duplicating the rows already in (a patient has no unique key when MRN and national id
    are blank).
16. **A row may still fail at the run** (something changed since the dry run, e.g. someone invited that address
    meanwhile); it is reported and the rest imported -- re-validating each row is what keeps every rule in force.
17. **The run re-reads the stored file and checks its SHA-256** rather than taking a second upload ("the same file
    hash after a dry run"): the administrator runs exactly what was checked.
18. **Staff locations by branch name (or id), `;`-separated**; care team by the clinician's work email (resolved
    inside the hospital, then held to the form's role and capacity checks). Names and emails are what an
    administrator has in a spreadsheet.
19. **Report messages never repeat a cell**: a message containing any of the row's values (e.g. DRF's
    `"x" is not a valid choice`) becomes "This value is not valid."
20. **AI work deferred during an import** (`core/common/tasks.py::ai_work_deferred`): testing found that a first-visit
    reading's assessment starts the AI summary and the care plan inline without a broker -- `schedule_summary=False`
    alone would still have made two AI calls per woman. Only the AI work waits for the `ai-sweeps` cron; scoring, the
    safety net and alerts are immediate.
21. **The access-log export is CSV and whole-hospital**: a PDF of 50,000 rows helps nobody, and a log row has no branch.
    A row belongs to the hospital through its user's hospital, the table's own RLS rule.
22. **The consent report counts `never asked`** for the hospital's patients (it has the denominator); the console's
    platform-wide counts do not (no denominator per purpose: a guess).
23. **Retention: one key for every generated office file** (`report_exports`: report exports, invoices, compliance
    exports); the 24-hour rules for unsaved uploads and bulk files stay fixed (a consent / privacy decision).
    Overrides are read straight from the table on each run (no cache: a cached value would outlive a change).
24. **Console exports use `GET`** as the master design wrote (`/activity/export/`), each one audited like a file-link
    mint.
25. **Folder names**: `Platform Admin — Plans & Billing`, `… — AI Usage`, `… — Security`, `… — Compliance` and
    `Bulk Onboarding` (the orchestrator's names); hospital billing in `Organization`, the two exports in `Reports`.

## Deferred / not built in this phase

- **A payment gateway** (card / wallet collection, webhooks, receipts): the interface only; payment is marked by hand.
- **Tax and e-invoicing** (FBR, sales tax), credit notes, proration of mid-month plan changes, automatic monthly
  invoice drafting (a person drafts each one; a sweep would be X9's "stored task" and needs the owner's billing cycle).
- **Emailing invoices**: the hospital is told in-app; the PDF leaves by signed link.
- **Two-factor for clinicians and patients**; requiring it for hospital administrators.
- **Per-row "skip invalid rows"** in bulk import; importing consents (never: each is hers to give); importing
  pregnancies' full obstetric history, appointments or readings beyond the first-visit labs.
- **An asynchronous bulk run** on a worker: ≤ 200 rows fit a request, and the AI work is deferred; with a broker the
  invitation emails already queue.
- **Retention for `AuditLog` / `PlatformAuditLog`** (kept; a legal retention period is the owner's decision).
- **Exchange-rate conversion of AI cost**, budgets and alerts on AI spend.
- Measuring the dashboards on production volumes (the query counts are fixed; their speed on large tables was not
  measured).

## Sources and licences

No clinical number is introduced. ISO 3166-1 alpha-2 country codes (existing validator). CIDR notation per RFC 4632 /
RFC 4291 (Python `ipaddress`). TOTP per RFC 6238 (existing). Not reviewed by an obstetrician: nothing new here is
clinical; the first-visit labs and their alerts are the existing D20 path.

## Fault injections (each protection removed, its test seen to fail, then restored)

(Filled in below after the runs.)

## Verification

(Filled in below after the runs.)
