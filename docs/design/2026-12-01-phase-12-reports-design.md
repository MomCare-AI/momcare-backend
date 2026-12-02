# Phase 12: Analytics, reports and exports

**Date:** 2026-12-02 · **Status:** In review · **Branch:** `feat/phase-12-reports` (stacked on Phases 0–11)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 12". Plan: this document.

## Goal

The hospital's reports come from the server instead of the portal paging through every patient
(`momcare_web/src/features/reports/hooks/useReports.ts` fetches all patients 100 at a time and aggregates in
the browser). Four parts: an executive report, WHO antenatal-care indicators where our data can compute them
honestly, CSV/PDF exports built off the request path with a signed link, and the clinician's daily population
insight (MC-041).

## What was built

App `modules/pregnancy/reports` (label `reports`). In `modules`, not `core`: it reads alerts, labs,
appointments, devices, transfers.

### Who may read a report (`scope.py`)

| Caller | Reach | `?location=` |
|---|---|---|
| `hospital_admin` | the whole hospital | narrows to one of its branches; another hospital's branch → 404 |
| a **location manager** (any staff account that is `Location.location_manager` of an active branch) | only the branches they manage | must be one of them, else 404 |
| other hospital staff, patients | 403 | — |

The reach is resolved once into a `ReportScope(organization_id, location_ids)`, and **every query names the
organisation and the branches explicitly** — the export worker runs under `bypass_rls()`, where RLS would
add nothing. Period: `from`/`to` (inclusive local days in the caller's display time zone), default the last six
calendar months (the portal's trend chart), at most 366 days.

### Executive report — `GET /api/reports/executive/?from=&to=&location=`

All sections are database aggregates (`COUNT … FILTER`, `percentile_cont`, `EXTRACT(EPOCH …)`, `date - date`);
no Python loop over patients, readings or alerts. A fixed number of queries per request (≈30 for the report
itself; the test asserts it does not grow when patients are added).

- **risk**: `current` — active pregnancies of active patients by the standing final level (latest reading in
  clinical time, the `current_risk()` rule as a subquery), `not_assessed` kept apart from Low; `period` —
  assessments by final level, level changes, low-confidence flags, raised by the safety net, and each pregnancy
  once at its **peak** level in the period.
- **enrolment**: per month — new pregnancies, new patients, transferred in (`PatientTransfer` completed to us,
  by `final_location`), transferred out (the sender's frozen `TransferredPatientSnapshot`, by `from_location`);
  totals; active now; pregnancies by status.
- **alerts**: raised in the period by level, source and resolution; acknowledged/resolved/still open; **time to
  acknowledge median and p90** (from `ladder_started_at` or `raised_at`, the escalation clock); escalation events
  by tier; alerts that reached tier 2/3; live now.
- **staff_workload**: per care-team member (provider/nurse/care manager): active patients on their team and
  alerts they acknowledged in the period; pregnancies without a provider/nurse/care manager; alerts acknowledged
  by someone not on the list (a former member, or the sender's staff before a transfer) counted, never named.
- **device_coverage**: patient-days (each open pregnancy's days in the period, enrolment to outcome/today),
  band reading days (distinct pregnancy × local day with a `device` reading), any-reading days, both as
  percentages; active pregnancies with a band now.
- **lab_reviews**: submitted, verified, rejected, pending now, submit → verify median and p90 hours.
- **appointments**: past appointments in the period by status; kept (completed), no-show, kept % of those
  marked either way, past still unmarked.

A rate with no denominator is `null`, never 0 (AGENTS.md "absent is not zero").

### WHO ANC indicators — `GET /api/reports/anc-indicators/?from=&to=&location=`

Cohort: the hospital's pregnancies whose **first contact** fell in the period — the earlier of the day the
pregnancy was opened here and its first staff-entered (`manual`) reading (onboarding's first-visit labs are one,
D20). Gestational age is derived from the EDD with the `obstetrics.PREGNANCY_LENGTH_DAYS` arithmetic written as
SQL; a pregnancy without an EDD is excluded (and counted as excluded) wherever GA is needed.

| Code | Definition here | Source |
|---|---|---|
| `first_contact_by_12_weeks` | GA at first contact ≤ 12+0 weeks / cohort with an EDD | WHO 2016 ANC model (first contact in the first 12 weeks); WHO SMART ANC indicator ANC.IND.01 (numerator: GA at first contact 12 weeks or less) |
| `bp_third_trimester` | ≥ 1 reading with systolic + diastolic on/after 28+0 weeks (until outcome or today) / cohort pregnancies that reached 28+0 under care | Lattof et al. 2020, BMJ Global Health 5:e002605, Table 3 (third-trimester BP measurement) |
| `hb_measured` | ≥ 1 haemoglobin value / cohort | WHO 2016 recommendation B.1.1 (full blood count to diagnose anaemia in pregnancy) |
| `anaemia_at_first_hb` | first Hb < 11.0 g/dL (trimesters 1, 3; also when the EDD is unknown) or < 10.5 (trimester 2, 14+0–27+6) / cohort with an Hb; `severe` < 7.0 | WHO 2024 Guideline on haemoglobin cut-offs, Table 3 — the constants and trimester boundaries are **imported** from `momcare_model.safety_net` (Phase 3), not retyped |

**Not computable** (returned with the reason): ≥ 8 contacts (a band reading is not a contact; contacts before the
platform/elsewhere are not recorded; a completed appointment is not checked to be an ANC contact), ANC4
coverage (needs a population denominator), ultrasound before 24 weeks (scans are not events; "EDD from
ultrasound" is the dating method), syphilis/HIV screening (not recorded analytes), iron–folic acid 90+ days
(medicines are free text), tetanus vaccination, GDM screening (OGTT not distinguished), experience of care.

### Exports — `POST /api/reports/exports/`, `GET /api/reports/exports/`, `GET /api/reports/exports/{id}/`

`{report: executive | anc_indicators | patient_list, format: csv | pdf, filters: {from, to, location}}` →
**202** with the export. `ReportExport` row (organisation, requester, report, format, normalised filters, the
caller's branch reach **frozen** in `location_ids`, the caller's time zone, status queued → running → ready |
failed, row count). Built through `enqueue()` (task `reports.build_export`, queue `default`; inline without a
broker). The worker loads the row by id under `bypass_rls()`; `run_export` never raises (a savepoint keeps a
database error inside the export when it runs inline in the request).

The file is a `MediaAsset(category=report_export, purpose=report_export)` stored by
`media.services.store_generated` in the same private storage as documents, unattached with
`expires_at = now + MOMCARE_REPORT_EXPORT_HOURS` (24): the existing `cleanup_media` / beat `media.cleanup`
removes the bytes; the export then reads `expired`. It is excluded from the patient-document upload categories
and never listed as a document (no patient). `GET …/{id}/` returns `download` = the Phase 6 signed link
(`links.mint_link`, 5 minutes, audited on mint and on download, served as `Content-Disposition: attachment`).

CSV: UTF-8 with BOM, cells starting `= + - @ \t \r` (other than plain numbers) prefixed with `'` (CSV/formula
injection). PDF: `reportlab` (added, pure Python; `uv add reportlab` worked on 3.14), every string escaped before
it reaches a `Paragraph`. The patient list: MRN, names, DOB, phone, branch, active, pregnancy status, EDD, GA,
current risk level, care team, last reading — no national ID, address or clinical notes; three queries whatever
the size.

### Population insight (MC-041) — `GET /api/reports/population-insight/`

Clinicians (provider, nurse, care manager with a staff record) only. `PopulationInsight` (organisation, user,
day, status pending | ready, source ai | statistics, content, stats, model) — **one per clinician per day**
(unique constraint). First ask of the day creates it and `enqueue()`s `ai.population_insight` (queue `ai`;
inline without a broker): 200 when ready, 202 while pending; a pending row older than
`MOMCARE_POPULATION_INSIGHT_RETRY_MINUTES` (15) is started again.

`population_stats(user)` = counts over the clinician's own active pregnancies (where they are provider, nurse or
care manager): patients, by trimester, current risk, level changes in 7 days, alerts in 7 days by level and
source, open unacknowledged, median minutes to acknowledge (30 days), patients without a reading in 7 days, open
missed-medicine flags, appointments next 7 days, no-shows (30 days), pending lab reviews. **Only that dict goes
into the prompt** — the test asserts no patient's name, id, date of birth or phone, no staff email, no hospital
name and no UUID appear in it. No AI (no key locally, a failed call, a blank answer): the same numbers as a
plain-statistics paragraph.

### Data and tenancy

| Table | Path | RLS (`reports/0002`) |
|---|---|---|
| `reports_reportexport` | `organization` (+ requester: views filter `requested_by = request.user`) | `organization_id = app.current_org_id` or bypass |
| `reports_populationinsight` | `organization` (+ views filter `user = request.user`) | same |

`media_mediaasset` gains the `report_export` category/purpose (choices only, `media/0005`). `/api/reports` is on
`AuditLogMiddleware`'s PHI prefixes. `scripts/verify_rls.py` covers both tables.

## Builder's calls

1. **Reports are computed on request, not stored.** Aggregates over one hospital are cheap at today's size and a
   stored report goes stale; the export stores the *file*, which is what is shared. Revisit with Phase 13's load
   tests (a materialised daily rollup if the executive report gets slow).
2. **Who reads a report:** the hospital admin and location managers (limited to their branches), as the brief
   asked. Care managers who manage no branch, providers and nurses get 403 — a report is governance; their own
   view is the population insight.
3. **A location manager's export is frozen to their branches at the request** (`location_ids`), so a worker,
   or a later change of who manages a branch, cannot widen it.
4. **An export is visible only to the person who asked** (another admin of the same hospital gets 404). The
   patient list is PHI; sharing it is a deliberate act outside the system, not a side effect of a shared list.
5. **The patient-list export is hospital_admin only** (even a location manager gets 403), and carries the
   minimum roster columns — no national ID, address or notes.
6. **Transfers out are counted from the sender's frozen snapshot**, by the branch she left; transfers in from
   the completed `PatientTransfer` by the branch she landed in. A transferred mother's live rows (pregnancies,
   alerts, readings) are the receiver's from the transfer on and appear only in its report — the sender never
   reads another tenant's live rows (Phase 11 deferred item closed).
7. **Time to acknowledge runs from the escalation clock** (`ladder_started_at` if a transfer restarted it, else
   `raised_at`), the same clock the ladder uses.
8. **Device coverage denominator = patient-days of open pregnancies** (not band-wearing days): the question is
   "how much of the time we were responsible for her did we see band data", so a woman with no band lowers it.
9. **ANC cohort = first contact in the period; first contact = opening day or an earlier manual reading.** Band
   windows and home lab uploads are not contacts. A transferred-in pregnancy keeps the sender's opening day
   (her first contact was then).
10. **"Before 12 weeks" = GA ≤ 12+0** (SMART ANC ANC.IND.01's "12 weeks or less").
11. **Anaemia uses the first recorded Hb of the pregnancy** with the trimester at that reading; unknown EDD →
    11.0 (the more sensitive line, as the safety net). No altitude/smoking adjustment (not recorded).
12. **No small-number suppression** in hospital reports: they are read by the hospital's own staff about its own
    patients (unlike the NGO's de-identified reports, which go outside the hospital).
13. **PDF with reportlab** (pure Python, ~1 dependency); a generic table renderer, landscape for the patient list.
14. **Insight day and cache:** one row per clinician per calendar day (server's current zone); counts
    over *their* care team only, so a hospital admin (no team) is refused rather than shown the whole hospital.
15. **Exports and the insight AI call use the existing seams** (`enqueue()`, `MediaAsset`, `mint_link`,
    `cleanup_media`, `generate_with_retries`, `get_ai_config()`), no new infrastructure, no new beat task.
16. **Per-user export throttle** (`DJANGO_THROTTLE_REPORT_EXPORT`, 30/hour), POST only.

## Deferred / not built in this phase

- **The frontend switch** from `useAllPatients()` to `GET /api/reports/executive/` (frontend repo).
- **A notification when an export is ready** — the client polls (exports are seconds inline today).
- **Scheduled/recurring reports and email delivery** — not in the roadmap item; also email would mean PHI in
  attachments.
- **≥ 8 ANC contacts and the other "not computable" indicators** — need data the platform does not record
  (contacts, scans, tests, supplements, vaccinations); listed in the response with reasons.
- **Report caching / materialised rollups** — Phase 13 (load tests decide).
- **Platform-wide (console) analytics across hospitals** — the console has its own overview; not asked here.

## Clinical sources

- WHO. *WHO recommendations on antenatal care for a positive pregnancy experience.* Geneva, 2016
  (ISBN 978-92-4-154991-2): the eight-contact model with the first contact in the first 12 weeks (contacts at
  12, 20, 26, 30, 34, 36, 38, 40 weeks); recommendation B.1.1 (full blood count for anaemia).
- WHO SMART Guidelines, *Antenatal care DAK / FHIR implementation guide*, indicator **ANC.IND.01** "Percentage of
  pregnant women with first ANC contact before 12 weeks of gestation" (numerator: GA at first contact 12 weeks
  or less; denominator: women with a first ANC contact in the reporting period), draft 0.3.0 (2025-06-24).
- Lattof SR, Moran AC, Kidula N, Moller AB, et al. *Implementation of the new WHO antenatal care model for a
  positive pregnancy experience: a monitoring framework.* BMJ Global Health 2020;5:e002605, Table 3 (blood
  pressure measured during ANC; in the third trimester).
- WHO. *Guideline on haemoglobin cutoffs to define anaemia in individuals and populations.* Geneva, 2024,
  Table 3 (pregnancy by trimester) — via `momcare_model.safety_net` (`HB_T1_T3_NORMAL_MIN`, `HB_T2_NORMAL_MIN`,
  `HB_SEVERE`, `T2_FIRST_WEEK`, `T3_FIRST_WEEK`).

Checked by web search on 2 Dec 2026 (the SMART ANC and BMJ pages themselves were not reachable from this
environment; the ANC.IND.01 wording and the Lattof Table 3 BP rows are from the search results' quotations of
those pages). **No new clinical threshold is introduced. None of this has been reviewed by an obstetrician.**

## Verification

**Tests** (`modules/pregnancy/reports/tests/`, 44): executive figures on a two-branch hospital (current and
period risk, alerts, ack median 20.0 / p90 28.0 minutes on 10 and 30, staff workload, device days), another
hospital contributing nothing, `?location=` narrowing and its 404s, the location manager limited to her branch,
provider / nurse / care manager / patient 403, period validation and month buckets, and **the query count staying
the same when four patients with readings and alerts are added**; ANC indicators on a hand-built cohort (each
numerator/denominator, exclusions, trimester-2 line vs the same value at 10 weeks, BP before 28 weeks not
counted, the not-computable list); exports (CSV and PDF built inline and downloaded through the signed link as an
attachment, patient list admin-only and naming only this hospital's patients, formula escaping, a location
manager's export frozen to her branch, validation, requester-only visibility across a colleague and another
hospital, audit rows for the request, the link and the download, expiry through `cleanup`, a failure reported as
`failed`, the worker task building a queued export with no request); the population insight (statistics
fallback, AI path with the prompt checked for names, ids, DOBs, phones, staff email, hospital name and any UUID,
daily cache with one AI call, each clinician her own patients, admin/patient 403, the worker task); after a
real Phase 11 transfer the sender counting her only as transferred out (also with its branch filter) and the
receiver as transferred in with her alert; **every Phase 12 endpoint served while the connection is a
NOBYPASSRLS role** (executive, ANC, three exports + detail + download link, PDF, insight); both tables
fail-closed in Postgres under a probe role. `test_every_denormalised_table_of_her_record_is_decided` (Phase 11)
caught `ReportExport` (it points at a `MediaAsset`) — declared kept with the sender: its file is a hospital
report, never on her record.

**Fault injection** (each protection removed, the named test seen failing, then restored): org filter dropped
from the pregnancy base queryset; branch narrowing ignored; a location manager allowed any branch; non-manager
staff given the whole hospital; patient list not admin-only; export not limited to its requester; export not
limited to requester or hospital; CSV formula escaping off; branch reach not frozen on the export; export file
never expiring; patients' names appended to the AI prompt; the insight counting the whole hospital instead of
her care team; transfers-out not read from the snapshot; the trimester-2 Hb line not applied. Two first
injections were **missed**, and why: removing the per-day lookup alone left the cache intact (the unique
constraint sent the second create to the existing ready row), and swapping `IsClinician` for `IsHospitalStaff`
alone left admins refused (the staff-record check). Each protection is two layers; removing both layers was
caught. Database faults on the test database: each table's policy made `USING (true)` — the fail-closed test
failed both times, and passed again once restored.

**Suite and tools:** `uv run pytest -q` — 2734 passed, 5 skipped; `ruff check .` clean; `ruff format` on changed
files; `mypy momcare_platform` no issues (790 files); `lint-imports` 2 kept, 0 broken; `makemigrations --check`
no changes; `scripts/verify_rls.py` all checks passed (two new Phase 12 checks).

**Against a running server:** `scripts/api_check/full_local.sh --show-errors` and
`RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role): 429 ok each; every
`Reports` request 2xx (Get Executive Report 200, Get ANC Indicators 200, Create Export 202 ready inline, List
Exports 200, Get Export 200 with a link, Get Population Insight 200 as the provider). The only ERR lines are the
three AI requests answering 503 without an OpenRouter key locally — no new ones.
