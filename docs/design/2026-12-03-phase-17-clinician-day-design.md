# Phase 17: ANC schedule, reminders and the clinician's day

**Date:** 2026-12-03 · **Status:** In review · **Branch:** `feat/phase-17-clinician-day` (stacked on
`feat/phase-16-foundations`)
**Master design:** `2026-12-03-phases-16-23-design.md` §0–§4, §5 (C1, C5, C7, C8), §6 "Phase 17", §7, §8, §9.
Roadmap tracker row 17. Plan: this document.

## Goal

Give the clinician a day that runs on the record rather than on memory: where each woman is in the WHO eight-contact
schedule (and which contact is overdue), which routine screens and preventive steps are due (GDM screen, aspirin
review, tetanus, iron and folic acid), a task inbox and an SBAR handover for the next shift, and -- for the
administrator -- how fast alerts are answered. All four items were built; the cut line (handover) was not needed.

## What was built

### 1. WHO eight-contact schedule and checklist (C1)
- `visits/schedule.py` (pure, table-tested): the eight contacts (WHO ANC 2016 rec. E.7; ≤12, 20, 26, 30, 34, 36, 38,
  40 weeks), each contact's status derived on read from the EDD and the visits' `contact_number`, and the per-contact
  checklist (`CHECKLIST`: ten items, each naming its WHO ANC 2016 recommendation).
- **Window rule (ours, labelled in every payload as not WHO's):** `due` from one week after the previous target
  (contact 1 from conception) to the end of the week after its own target (contact 1 until 12+6); `overdue` after
  that until the next target (empty for 34/36/38 weeks, two weeks apart); `missed` once the next target is reached,
  a later contact is done, or her first contact here came after the window closed (`before_booking: true`);
  `upcoming` before; `done` when a visit holds it; `not_applicable` once the pregnancy ended (a contact missed
  before stays missed); `unknown` without an EDD. Contact 8 stays overdue until the pregnancy ends.
- The visit's `checklist` (Phase 16's placeholder refused anything) now takes `{code: answer}`: codes from
  `CHECKLIST`, answers `done | not_done | declined | not_applicable`; anything else is 400. It is correctable for
  24 hours like the rest of the visit (whole-map replace).
- `visits/services.py`: `contact_rows` (DB → schedule), `pregnancies_with_overdue_contact` (the same rule as SQL),
  `patients_with_overdue_anc_contact` (the care activity, via importlib from core).
- Endpoints: staff `GET /api/pregnancies/{id}/anc-schedule/` (contacts with window dates, visits, BP/weight measured,
  checklist recorded per contact, booking contact, per-item summary, next contact, counts, rule, sources); hers
  `GET /api/my-anc-schedule/` (target week/date, status, English + Urdu label, next contact with a message; no
  checklist); her home gains `next_contact`; her data export gains `anc_schedule` (as her app shows it).
- Care activity `?care_activity=anc_contact_overdue` and its `dashboard-kpis` count.
- ANC indicators (`reports/anc.py`): `anc_4_contacts`, `anc_8_contacts` (pregnancies delivered in the period, by
  distinct days with a visit up to the delivery) and `bp_every_contact` (pregnancies seen in the period whose every
  visit recorded a BP; plus contact-level counts) are computed; `anc_4_contacts_coverage` (population) stays not
  computable; the tetanus, GDM and IFA reasons now say what Phase 17 records and why it is not yet a rate.
- Feature key: part of `antenatal_visits`.

### 2. Clinical reminders (C5)
- New app `modules/pregnancy/reminders` (label `reminders`): `catalogue.py` (four reminders, windows, sources,
  applicability), `ClinicalReminderAction` (`reminders.0001–0002`), `services.state_of` (the one rule) and
  `pregnancies_with_due_reminder` (the same rule as SQL).

  | Code | Window (GA) | Applies | After the window | Care activity |
  |---|---|---|---|---|
  | `gdm_screen` | 24+0 – 28+6 | not with `diabetes == yes` | `overdue` (still worth doing) | `gdm_screen_due` (due + overdue) |
  | `aspirin_review` | 12+0 – 19+6 | a high-risk factor yes **or unanswered**; all six no → not applicable | `missed` | `aspirin_review_due` |
  | `td_vaccination` | from booking | always | — (a dose with `next_due_on` reopens on that day) | `td_due` |
  | `ifa_counselling` | from booking | always | — | `ifa_review_due` |

- **Never prescribes, orders or closes itself:** only a clinician's recorded action changes the state (latest per
  code wins: done / not_indicated / declined / deferred-until); glucose values are shown as possible evidence
  (latest readings and verified lab results), never acted on. Recording "aspirin started" creates no medicine
  (tested); a prescription stays the provider's, through the care plan.
- `ClinicalReminderAction` is append-only **in the database**: a trigger refuses DELETE and any UPDATE except of
  `organization_id` -- the one change a transfer makes (`momcare_refuse_change_except_tenant()`).
- Endpoints: `GET /api/pregnancies/{id}/reminders/` (staff), `POST …/reminders/{code}/actions/` (clinicians),
  `POST …/reminders/{code}/task/` (clinicians; one open task per reminder, DB-enforced; needs `clinical_tasks` too).
- Care activities `gdm_screen_due`, `aspirin_review_due`, `td_due`, `ifa_review_due` and their KPI counts.
- Feature key `clinical_reminders`.

### 3. Task inbox and SBAR handover (C7)
- New app `modules/pregnancy/clinical_tasks` (label `clinical_tasks`): `ClinicalTask`, `ShiftHandover`,
  `HandoverItem` (`clinical_tasks.0001–0002`, RLS on each row's `organization_id`).
- **Reach** (`services.visible_tasks` / `visible_handovers`): hospital admin = whole hospital; provider / nurse /
  care manager = their branches (`User.locations`) plus tasks assigned to or written by them; a draft handover is
  its author's alone; a submitted one is seen across its branch, by its recipient and author. Another hospital's
  or an uncovered branch's row is 404.
- Tasks: priority routine/soon/urgent, due time, assignee (staff of the hospital), source manual/reminder/handover/
  referral/alert, open → done | cancelled. `task_assigned` in-app to the assignee (not to oneself); no email, no
  ladder.
- Handovers: draft → submitted → acknowledged; immutable once submitted (409); acknowledged by its recipient, or by
  anyone at the branch except its author when it names none; `handover_received` in-app on submit.
- **Prefill** (`prefill.py`, deterministic, not AI): the branch's active pregnancies with a live alert, a High
  current risk, an open task or an overdue WHO contact (the last only while `antenatal_visits` is on), sickest
  first, with S/B/A pre-written from the record and R from her open tasks; at most 200 (`truncated`).
- Endpoints: `GET|POST /api/tasks/` (filters `assigned_to=me|<staff>`, `status`, `patient`, `location`, `priority`,
  `due=overdue|today|upcoming|none`), `GET|PATCH /api/tasks/{id}/`, `POST …/complete/`, `POST …/cancel/`;
  `GET /api/handovers/prefill/?location=`, `GET|POST /api/handovers/`, `GET|PATCH /api/handovers/{id}/`,
  `POST …/submit/`, `POST …/acknowledge/`.
- Transfer (design 4.2): both kept with the sender; the acceptance cancels her open tasks at the sender (new
  `PatientTransferEvent` `tasks_cancelled`, `summary.tasks_cancelled`); her name is copied onto tasks and items so
  the sender's records stay readable (`on_this_record: false`).
- Feature key `clinical_tasks`.

### 4. Alert response-time dashboard (C8)
- `reports/alert_response.py`, `GET /api/reports/alert-response/?from=&to=&location=&group_by=` (clinician |
  location | level | source), reach exactly `reports/scope.py`. Per group and in total: alerts, acknowledged,
  median/p90 minutes to acknowledge (acknowledged ones) and to resolve (clinician-resolved ones), resolved by
  recovery, resolved without acknowledgement, still open, highest tier, reached tier 3; durations from
  `escalation_clock_start`. One grouped query, one totals query, one names query (tested).
- Export through `POST /api/reports/exports/` with `report=alert_response` and `filters.group_by` (CSV/PDF).

### Also changed
- Notifications: types `task_assigned`, `handover_received`; targets `task`, `handover` (`notifications.0010`).
- Feature catalogue: `clinical_reminders`, `clinical_tasks` (switchable); `antenatal_visits` covers the schedule.
- `ReportExport.report` gains `alert_response` (`reports.0003`); `PatientTransferEvent.kind` gains
  `tasks_cancelled` (`transfers.0003`); `_DENORMALISED` gains `ClinicalReminderAction`; `KEPT_WITH_SENDER` gains
  `ClinicalTask` and `HandoverItem`.
- Audit log PHI prefixes: `/api/tasks`, `/api/handovers`, `/api/my-anc-schedule`, and Phase 16's `/api/visits`,
  `/api/my-visits` (they were missing).
- Patient list: `select_related("user")` -- the list's `language` read her account once per row (found by this
  phase's query-count test).

## Data model

| Table | Change | RLS | Transfer |
|---|---|---|---|
| `reminders_clinicalreminderaction` | new; append-only trigger (UPDATE only of `organization_id`) | `organization_id` | moved |
| `clinical_tasks_clinicaltask` | new; one open task per (pregnancy, reminder) partial unique index | `organization_id` | kept with sender; open ones cancelled |
| `clinical_tasks_shifthandover` | new | `organization_id` | (no patient) |
| `clinical_tasks_handoveritem` | new | `organization_id` | kept with sender |
| `visits_clinicalvisit` | `checklist` now validated (no migration) | existing | moved |
| `reports_reportexport`, `transfers_patienttransferevent`, `organization_notification` | choice lists widened | existing | — |

## Endpoints

| Method | Path | Who |
|---|---|---|
| GET | `/api/pregnancies/{id}/anc-schedule/` | hospital staff |
| GET | `/api/my-anc-schedule/` | her (enrolled) |
| GET | `/api/pregnancies/{id}/reminders/` | hospital staff |
| POST | `/api/pregnancies/{id}/reminders/{code}/actions/` | clinicians |
| POST | `/api/pregnancies/{id}/reminders/{code}/task/` | clinicians |
| GET, POST | `/api/tasks/` | hospital staff (reach above) |
| GET, PATCH | `/api/tasks/{id}/` | hospital staff |
| POST | `/api/tasks/{id}/complete/`, `/api/tasks/{id}/cancel/` | hospital staff |
| GET | `/api/handovers/prefill/?location=` | hospital staff (a branch they cover) |
| GET, POST | `/api/handovers/` | hospital staff (writing: a staff record) |
| GET, PATCH | `/api/handovers/{id}/` | read: reach above; change: author, draft only |
| POST | `/api/handovers/{id}/submit/`, `/acknowledge/` | author / recipient (or the branch) |
| GET | `/api/reports/alert-response/` | hospital admin, location managers |
| (changed) | `GET /api/patients/?care_activity=` (5 new values), `dashboard-kpis`, `my-home`, visit checklist, report exports, ANC indicators | — |

Postman: web `Pregnancy Visits → Get ANC Schedule` (+ Create/Update Visit with the checklist), `Clinical Reminders`
(3), `Tasks` (6), `Handovers` (7), `Reports → Get Alert Response Times` (+ Create Export description),
`Patients → List Patients by Care Activity` (+ List / Search Patients and Get Dashboard KPIs descriptions); mobile
`My Visits → Get My ANC Schedule` (+ List My Visits, Get My Home descriptions). `chain_ids.py` saves `task_id` and
`handover_id`; the runner runs `Clinical Reminders` as the provider and `Tasks`/`Handovers` as the nurse.
`seed_api_check` assigns the seed's care team to the main branch, adds a mother at 28+3 weeks first seen nine weeks
ago (contact 3 overdue, GDM screen due: `anc_patient_id`, `anc_pregnancy_id`), an open task to cancel
(`cancel_task_id`), a submitted handover from the provider to the nurse (`ack_handover_id`) and `task_due_at`.

## Builder's calls

1. **The schedule's window rule is the master design's, made exact in days** (due through target + 1 week + 6
   days; contact 1 through 12+6) and labelled ours in every payload (`rule`).
2. **A later contact done turns an open earlier one into `missed`** (not only reaching the next target): Phase 16's
   default numbering gives a 16-week visit contact 2, and leaving contact 1 "overdue" after she was seen would fill
   the care activity with women who came.
3. **A contact whose window closed before her first contact here is `missed` (`before_booking: true`) at once,
   never `overdue`**: the design's "missed when the next target is reached" would list every late booker as overdue
   for a contact the hospital never had a chance at. Booking = the earlier of the day the pregnancy was opened here
   and her first visit.
4. **Contact 8 stays `overdue` until the pregnancy ends** (no next target); a pregnancy still open past 42 weeks is
   worth a prompt (often a delivery nobody recorded).
5. **Statuses are taken on the outcome day for an ended pregnancy**; open ones become `not_applicable`, missed ones
   stay missed. Phase 18's birth record will route this through the derived `phase`.
6. **Checklist placement**: items whose WHO text gives the timing say `timing_basis: "who"` (B.1.5/B.1.6 every
   visit, B.2.4 before 24 weeks); the rest (`"ours"`) sit at her first contact (B.1.1, B.1.2, B.1.3, B.1.7, C.5),
   every contact (A.2.1) or contact 3 (B.1.4, the 24–28-week screen). BP and weight are not items: they are read
   from the visit (`measurements`).
7. **Checklist answers are `done | not_done | declined | not_applicable`**, any known code accepted at any contact
   (a test done early or late is still done); correctable for 24 hours as a whole map.
8. **"Today" is the server's date for staff views and the care activity, her location's date for her app** (the
   SQL care activity needs one date for every row; the staff schedule uses the same so the two agree).
9. **Aspirin review is due when a high-risk factor is unanswered, not only when one is yes** (absent is not zero);
   all six answered no → not applicable. Moderate risk factors (USPSTF/NICE) are not evaluated: the clinician's
   judgement, noted in the reason.
10. **The six high-risk factors follow WHO 2011 / USPSTF 2021** (multiple pregnancy high); NICE NG133 lists it as
    moderate -- noted in the catalogue.
11. **GDM after 28+6 is `overdue` (still worth doing) and in the care activity; aspirin after 19+6 is `missed`
    (WHO: start before 20 weeks) and is not.** Td and IFA have no window: due from booking until recorded.
12. **Td doses carry their number (1–5) and the next-dose date the clinician enters**; the reminder reopens on that
    date. No dose interval is computed (never scheduling on its own).
13. **`not_indicated` needs a note; a deferral ends in the future and not after her EDD; a done date is not in the
    future nor (except a Td dose) before the pregnancy began; GDM evidence must be her own verified glucose result
    at this hospital.**
14. **The reminder history is append-only in the database, except for the tenant move a transfer makes** (a new
    trigger function): the shared `momcare_refuse_change()` would have made her history the one part of her record
    that could not follow her.
15. **Hospital staff read reminders (the administrator included); only clinicians act** -- the visits' line. The
    design said "hospital_admin reads counts"; reading one pregnancy's reminders is no wider than her record.
16. **A reminder becomes at most one open task** (partial unique index; a second ask is 409 with the task), the task
    titled with the reminder's label; making a task does not change the reminder.
17. **Switched-off features**: their care-activity filter answers 403 `feature_disabled`; their dashboard counts are
    `null` (absent, never 0); her home's `next_contact` is null.
18. **Task reach adds "assigned to me / written by me"** to the branch rule, so an assignee always sees her work;
    a provider/nurse/care manager with no branch sees only that.
19. **Tasks: due time not in the past; a task without a patient needs a branch** (default: your only branch);
    anyone in reach may complete or cancel (cancel needs a reason); edits only while open.
20. **The patient row is read through a hospital-filtered prefetch** (tasks, handover items) and reminder authors
    through a hospital-filtered user prefetch, so after a transfer the application shows the copied name / no
    author exactly as RLS would -- not relying on the database alone (the transfer test caught the difference,
    since tests run as a BYPASSRLS role).
21. **Handover rules**: a draft is invisible to everyone but its author; items replaced as a whole while a draft;
    one item per patient of the hospital (patients are not branch-scoped for clinicians anywhere else, and she may
    have moved branch during the shift -- the API check found exactly that), at least one SBAR field, ≤ 20 task ids
    (her open tasks the author can see); a shift ends
    after it starts, lasts ≤ 24 hours and ends ≤ a day from now; only staff (with a staff record) write handovers;
    an open handover may be acknowledged by anyone at the branch except its author.
22. **The prefill's Recommendation lists her open tasks and nothing else**; S/A are facts from the record (alerts with
    their reasons, the overdue contact; latest risk with the safety net's reasons). At most 200 patients.
23. **Alert response by `clinician` = who acknowledged it** (nobody = its own group); time to resolve counts only
    clinician-resolved alerts (recovery measures her readings); a worsening clears an earlier acknowledgement, so the
    time runs to the one that stands; durations from `escalation_clock_start`.
24. **The alert response report is not behind a feature switch** (like the executive and ANC reports); its export
    is, through `report_exports`.
25. **ANC 4+/8+ count distinct visit days up to the delivery among pregnancies delivered in the period; BP at every
    contact is per pregnancy seen in the period** (contact-level counts beside it). Both say they are undercounts of
    structured visits since Phase 16.
26. **Her schedule's Urdu labels and messages are our own translation**, unreviewed (like the danger-sign
    catalogue's); her visit list keeps its paginated envelope (no `next_contact` there): the next contact is on her
    schedule and home.
27. **The API-check seed's ANC example is at 28+3 weeks, not 26**: under the design's own window rule contact 3 is
    still due until 27+6.
28. **The seed's care team now covers the main branch** (staff invites require a branch for these roles; tasks and
    handovers are reached by branch).

## Deferred / not built in this phase

- **Moderate pre-eclampsia risk factors** (nulliparity, age, BMI, interval > 10 years, family history): not
  evaluated; the aspirin review relies on the clinician for them.
- **`epds_screen` and `pnc_contact_due` reminders, postnatal care activities**: Phase 18 (with the birth record and
  the derived `phase`). Until then "after the birth" is "the pregnancy ended".
- **Tetanus / GDM-screening / IFA ANC indicators**: the data starts now; computed once a cohort has passed through.
- **Tasks from alerts and referrals** (`source` values exist): no producer yet (referrals are Phase 21).
- **A notification when a task falls overdue** (no sweep; derived on read, `due=overdue`).
- **Phase 16's visit `location` prefetch is not hospital-filtered** (after a transfer the receiver would read the
  sender's branch name in the application layer; RLS hides it in production) -- noted, not changed here.
- Web/app UI (frontend repositories).

## Clinical sources

(The build environment had no network to WHO, ADA, USPSTF or NICE: every reference below is from the master design's
source register and the builder's knowledge, listed for the obstetric review's source check.)

- **WHO ANC 2016** -- *WHO recommendations on antenatal care for a positive pregnancy experience*, 2016 (ISBN
  978-92-4-154991-2): E.7 (eight contacts; Ch. 3.E Table 3: ≤12, 20, 26, 30, 34, 36, 38, 40 weeks), A.2.1 (daily iron
  30–60 mg + folic acid 400 µg), B.1.1 (FBC / haemoglobin), B.1.2 (midstream urine culture), B.1.3 (IPV enquiry),
  B.1.4 (hyperglycaemia classified by WHO 2013), B.1.5 (tobacco, every visit), B.1.6 (substances, every visit),
  B.1.7 (HIV and syphilis testing), B.2.4 (one ultrasound before 24 weeks), C.5 (tetanus toxoid). CC BY-NC-SA 3.0
  IGO: recommendation numbers cited, wording our own.
- **ADA 2025** -- Standards of Care in Diabetes 2025, section 2: screen for GDM at 24–28 weeks in those not
  previously diagnosed. Facts with citation.
- **WHO 2013** -- *Diagnostic criteria and classification of hyperglycaemia first detected in pregnancy*
  (WHO/NMH/MND/13.2): 75 g OGTT fasting 5.1–6.9 mmol/L, 1 h ≥ 10.0, 2 h 8.5–11.0 (shown as reference only; nothing is
  classified).
- **WHO 2021** -- recommendation on antiplatelet agents for the prevention of pre-eclampsia (low-dose aspirin for
  high-risk women, started before 20 weeks); **WHO 2011** pre-eclampsia recommendations (the high-risk list);
  **USPSTF 2021** (JAMA 2021;326(12):1186–1191: the same six high-risk factors, low-dose aspirin after 12 weeks);
  **NICE NG133** (2019) 1.1.2.
- **WHO 2017** tetanus position paper (Wkly Epidemiol Rec 2017;92(6):53–76); **Pakistan EPI** Td schedule for women
  of child-bearing age (the national document to be confirmed).
- **Lattof et al. 2020** (BMJ Glob Health 5:e002605, Table 3) for the BP-at-contact indicator.
- **Not reviewed by an obstetrician:** the window rule, the checklist placement, the reminder windows, the
  applicability rules and the indicators' definitions.

## Fault injection (each protection removed, its test seen failing, restored)

1. The overdue-contact SQL without "no visit holds this or a later contact" →
   `test_the_care_activity_sql_agrees_with_the_schedule_on_every_boundary` fails.
2. The schedule ignoring a later contact done → `test_a_later_contact_done_turns_an_open_earlier_one_into_missed`.
3. The schedule ignoring "missed before booking" → `test_a_window_closed_before_her_first_contact_here_is_missed_before_booking`.
4. The visit checklist accepting unknown codes → `test_a_checklist_takes_only_known_codes_and_answers`.
5. Her schedule carrying visit detail → `test_her_schedule_is_plain_words_without_clinical_detail`.
6. A switchable care activity ignoring its feature switch →
   `test_switched_off_the_care_activity_is_refused_and_its_count_is_absent`.
7. The reminder SQL treating any deferral as closing → `test_the_care_activity_sql_agrees_with_the_reminder_rule`.
8. A reminder action opening a task by itself → `test_no_reminder_ever_creates_a_medicine_an_order_an_alert_or_a_task`.
9. Unanswered history read as "no" for the aspirin review → `test_applicability_follows_her_recorded_history`.
10. GDM evidence not limited to her pregnancy → `test_a_gdm_screen_can_name_her_glucose_result_as_evidence` (first
    seen still passing: another woman's result at the same hospital was not tested; the test now names one).
11. The reminder history's append-only trigger not created (migration edited, `--create-db`) →
    `test_the_history_is_append_only_in_the_database_except_a_transfer_move`.
12. Tasks not narrowed to the branch → `test_branch_reach_and_tenancy`.
13. Her patient row read unscoped after a transfer → `test_a_transfer_cancels_her_open_tasks_and_keeps_the_senders_records`
    (this test found the gap first: tests run as a BYPASSRLS role).
14. The transfer leaving her open tasks open → the same transfer test.
15. Drafts visible to everyone; a submitted handover still changeable; anyone acknowledging →
    `test_draft_submit_acknowledge` (three injections).
16. The empty-`Q()` OR that narrowed an administrator with a staff record to their own handovers (the bug as first
    written) → `test_an_administrator_with_a_staff_record_still_sees_every_submitted_handover`.
17. Time to resolve including closures by recovery → `test_by_clinician`; durations from the raise instead of the
    ladder clock → `test_a_transferred_alert_counts_on_the_receivers_clock`.
18. ANC 4+/8+ counting a visit after the delivery → `test_contact_indicators_count_structured_visits`.

## Verification

- **Tests added: 147** -- `visits/tests/test_phase17_schedule_rule.py` (49: every contact boundary of all eight
  windows, later-done, before-booking, ended pregnancy, no EDD, window dates, next contact, checklist placement),
  `visits/tests/test_phase17_anc_schedule.py` (15: SQL = schedule over 672 boundary cases, staff view with BP/weight
  and checklist, tenancy/roles, checklist validation and 24-hour correction, her view's exact keys, enrolment, home,
  care activity + count, switch off, fixed query counts, data export), `reminders/tests/test_phase17_reminders.py`
  (37: windows on every boundary, applicability, no EDD, evidence, deferral, Td doses, 13 refused bodies, glucose
  evidence scoping, **no medicine/order/alert/task**, permissions/tenancy, ended pregnancy, the append-only trigger
  and its transfer exception, SQL = rule over 500+ cases, care activities + counts, switch off, query count, tasks
  from a reminder), `clinical_tasks/tests/test_phase17_tasks.py` (15), `clinical_tasks/tests/test_phase17_handovers.py`
  (19, including the transfer), `reports/tests/test_alert_response.py` (6), `reports/tests/test_anc.py` (+1), and the
  Phase 16 feature-gate table (+5 rows).
- Existing tests changed only where the design changes a pinned fact: the dashboard-KPI shape (+5 keys), the
  transfer's event list and count (+`tasks_cancelled`), the ANC not-computable list (`anc_8_contacts` is computed now).
- `uv run pytest -q -p no:cacheprovider` (after `--create-db`): **3219 passed, 5 skipped** (Phase 16: 3072 passed, 5 skipped).
- `uv run ruff check .`: all checks passed; `ruff format` on the changed files; `uv run mypy momcare_platform`: no
  issues in 952 files; `uv run lint-imports`: 2 contracts kept; `makemigrations --check --dry-run`: no changes;
  `manage.py spectacular --validate --fail-on-warn`: 0 warnings.
- `uv run python scripts/verify_rls.py --fresh`: all checks passed (109 OK), including the new ones: the four tables
  scoped 0 / own 1; the reminder history's UPDATE and DELETE refused even through the bypass (UPDATE/DELETE granted to
  the probe so the trigger, not a missing privilege, refuses), its tenant move allowed; the NGO-session check covers
  the new hospital tables automatically.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role): **504 ok; ERR only the
  three AI-without-key 503s**; every new request 2xx (Get ANC Schedule, the 3 Clinical Reminders, 6 Tasks, 7
  Handovers, Get Alert Response Times, List Patients by Care Activity, Get My ANC Schedule); the 4xx set is exactly
  Phase 16's (the documented ones). Its first run found two real problems: the seed's care team covered no branch (so
  tasks and handovers had nowhere to belong -- the seed now assigns the main branch, like a real staff invite), and
  the main mother had moved branch during the run, so a handover about her was refused (items now take any patient of
  the hospital -- builder's call 21).
- Against a running server on the API-check database as the restricted role (`exercise17.py` in the build
  scratchpad): `?care_activity=anc_contact_overdue` lists the 28+3-week mother; her schedule reads contact 1 missed
  before booking, 2 missed, 3 overdue, 4 due; the KPI counts (`anc_contact_overdue` 1, `gdm_screen_due` 5, `td_due` 7,
  `ifa_review_due` 7); her reminders gdm due / aspirin missed / Td and IFA due, a GDM "done" recorded (201, author
  named), a made-up action 400; a task at a branch the nurse does not cover refused (`location_required`), created at
  hers, completed; the prefill listed the main mother (`live_alert`, `high_risk`); a handover created, submitted,
  acknowledged by the provider; alert response by clinician (5 alerts, "Not acknowledged" and the provider); her
  schedule message "Your next check-up is around 30 weeks (14 Jan 2027)."; her home `next_contact` 4. No 500 in the
  server log.
