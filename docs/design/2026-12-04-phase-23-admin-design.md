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

30 protections, each removed in turn by a script (`git checkout` restored each; the tree was clean after), its test
run and seen to **fail** -- #2 only after the test was strengthened, explained below:

| # | Protection removed | Test that failed |
|---|---|---|
| 1 | X14 -- *added* a billing gate to sign-in (past_due / cancelled refused) | `test_no_billing_state_changes_any_clinical_endpoint` |
| 2 | the readings counter's hospital filter -- **the test first still passed** (it asked for both hospitals at once, so grouping kept the numbers right); it now also asks for one hospital under the bypass, and fails | `test_usage_is_derived_from_the_source_rows` |
| 3 | issue only after the month ends | `test_issuing_is_refused_mid_month_and_inside_the_trial` |
| 4 | no invoice inside the trial | same test |
| 5 | an issued invoice shows its frozen figures (payload made live) | `test_an_invoice_freezes_usage_and_prices_when_issued` |
| 6 | a paid invoice cannot be voided | `test_mark_paid_and_void_follow_the_status` |
| 7 | the hospital's invoices scoped to it | `test_the_invoice_pdf_leaves_by_a_signed_link_for_its_own_hospital_only` |
| 8 | the hospital never sees the console's notes / feature comparison | `test_the_hospital_admin_reads_its_subscription_without_the_consoles_note` |
| 9 | AI cost null when not reported (made "0") | `test_ai_usage_sums_the_reported_cost_only_and_counts_the_rest` |
| 10 | no email address on the security overview (added) | `test_the_security_overview_counts_without_naming_an_address` |
| 11 | the IP allow-list on console requests | `test_outside_the_allow_list_the_platform_admin_is_refused_everywhere` |
| 12 | the IP allow-list at sign-in | same test |
| 13 | the IP allow-list on `/admin/` | same test |
| 14 | `confirm_lockout` before shutting yourself out | `test_a_rule_that_shuts_out_the_caller_needs_confirm_lockout` |
| 15 | break-glass | `test_break_glass_switches_enforcement_off` |
| 16 | the console refusal's event written after DRF's rollback | `test_outside_the_allow_list_…` (event list) |
| 17 | the platform MFA requirement binds platform admins only | `test_the_platform_mfa_requirement_does_not_bind_a_hospital_admin` |
| 18 | retention bounds | `test_retention_changes_only_operational_periods_inside_their_bounds` |
| 19 | the prune reads the effective retention (setting hard-coded) | same test |
| 20 | console consent compliance is counts only (patient ids added) | `test_consent_compliance_is_counts_only` |
| 21 | formula-safe CSV cells | `test_the_activity_log_exports_as_a_formula_safe_csv_behind_a_signed_link` |
| 22 | the dry run calls no service (made it create) | `test_a_patient_dry_run_calls_no_service` |
| 23 | a file with errors is never run | `test_a_dry_run_with_a_bad_row_creates_nothing_and_echoes_no_value` |
| 24 | the stored file's SHA-256 is checked | `test_a_changed_or_expired_file_is_never_run` |
| 25 | a message never repeats a cell | `test_the_report_never_holds_a_value_even_in_a_message` |
| 26 | duplicates within the file | `test_patient_rows_meet_every_rule_of_the_form` |
| 27 | an import defers its AI work | `test_running_patients_onboards_them_like_the_form_without_inline_ai` |
| 28 | imports scoped to the hospital | `test_only_the_hospital_admin_of_that_hospital` |
| 29 | the compliance exports are the hospital admin's only | `test_compliance_exports_are_the_hospital_admins_only` |
| 30 | the access log is the hospital's own | `test_the_access_log_export_holds_only_this_hospitals_rows` |

Found by testing rather than injected: the console refusal's sign-in event vanished with DRF's rollback (builder's call
12); a first-visit reading started the AI summary and care plan inline during an import (call 20); the job lock failed
with "FOR UPDATE cannot be applied to the nullable side of an outer join" (now `of=("self",)`); the AI aggregates'
`cost` annotation shadowed the column its own filter read ("aggregate functions are not allowed in FILTER"); the
transfer coverage test asked for a decision on `Invoice` and `ImportJob` (kept with the sender).

## Verification

- **Tests added: 71** (with parametrisation) -- `core/billing/tests/test_phase23_billing.py` (plans and their
  validation, subscriptions and the trial, the hospital's read, derived usage incl. month boundaries and one-hospital
  reads, fixed query counts, the invoice lifecycle and freeze, trial / mid-month / duplicate refusals, mark-paid and
  void, the signed PDF and cross-hospital 404s, console-only doors, key and value absence, **X14 with a past-due and a
  cancelled subscription**), `core/platform_admin/tests/api/test_phase23_admin.py` (AI usage figures, null cost,
  no text, fixed queries, bad windows; the security overview without an address or hash, fixed queries, the events
  list; the IP allow-list's confirm-lockout, its three doors, hospital accounts unaffected, break-glass, CIDR
  validation; two-factor for a hospital administrator and the platform switch not binding it; consent counts only;
  the formula-safe activity export; retention bounds, fixed rules and the prune reading the override),
  `core/bulk_import/tests/test_phase23_bulk_import.py` (templates; a dry run with bad rows that creates nothing and
  echoes nothing; a clean staff run inviting passwordless accounts; a row failing at the run alone; a patient dry run
  calling no service; a patient run like the form with no inline AI and the severe-value alert; every form rule incl.
  in-file duplicates; unreadable files, limits, BOM; a changed or expired file; tenancy, roles, the feature switch;
  no value in a message), `modules/pregnancy/reports/tests/test_phase23_compliance_exports.py` (admin-only, the access
  log's hospital and formula safety, CSV-only and whole-hospital, the consent report with `never asked`), plus
  `bulk_import` in the Phase 16 feature-gate coverage and the Phase 9 two-factor test updated (a nurse, not a hospital
  administrator, is now the role refused enrolment).
- `uv run pytest -q -p no:cacheprovider --create-db`: **3657 passed, 5 skipped** (Phase 22 ended at 3586); the 70
  Phase 23 tests re-run green after the last one-line guard (no hospital = no invoices on the hospital side).
- `uv run ruff check .`: all checks passed; `ruff format` on every changed file; `uv run mypy momcare_platform`: no
  issues in 1167 source files; `uv run lint-imports`: 2 contracts kept; `makemigrations --check --dry-run`: no
  changes; `manage.py spectacular --validate --fail-on-warn`: 0 warnings.
- `uv run python scripts/verify_rls.py --fresh`: **all checks passed**, including the new ones
  (`billing_subscription`, `billing_invoice`, `bulk_import_importjob`: unscoped 0, own 1, not the other's, an NGO
  session 0, bypass 2; `platform_admin_platformadminiprule` platform-only; `billing_plan` and
  `platform_admin_retentionsetting` without RLS by design).
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role): **740 ok, 3 errors --
  the three AI-without-key 503s only**; every one of the 42 new requests answered 2xx (the console's plans, the trial
  hospital switched to active, an invoice drafted, issued, its PDF linked, marked paid, a draft voided; the three AI
  usage views; the security overview, auth events and an inactive IP rule created, read and changed; the activity
  export, consent counts, a retention change and its reset; the hospital's subscription, invoices and invoice PDF; the
  two compliance exports; the bulk templates, an upload with one bad row (202 `invalid`), its report and the seed's
  clean import run). The 29 4xx are the documented ones of earlier phases.
- Exercised against a running server as the restricted role: the API check above is that run (runserver on a fresh
  database, every request through the real login of its folder's role).
- Fault injection: the 30 protections in the table above, each seen failing with the protection removed and passing
  restored.
