# Phase 18: Birth, postnatal care and mental health

**Date:** 2026-12-03 · **Status:** In review · **Branch:** `feat/phase-18-birth-postnatal` (stacked on
`feat/phase-17-clinician-day`)
**Master design:** `2026-12-03-phases-16-23-design.md` §0–§4 (X1 the episode phase, X2 the `mental_health` alert
source, X3, X8), §5 (C3, C4, C9, and C5's deferred rows), §1.2 gap 1, §6 "Phase 18", §7, §8, §9. Roadmap tracker row
18. Plan: this document.

## Goal

Carry the episode past the birth: record the birth and its babies, follow the WHO postnatal contacts, screen for
depression (EPDS / PHQ-9) with a safe path for a self-harm answer, end the episode through one service that never
closes an alert silently, and print an antenatal card and a discharge summary. All four items were built; the cut line
(printouts) was not needed. The one-hour Urdu PDF spike was run and its result is below.

## What was built

### 1. The episode's phase and `end_episode()` (X1, gap 1)
- **Phase, derived (one home):** `core/common/obstetrics.py` gains `episode_phase(delivered_at, at)`,
  `postnatal_day()`, `gestational_age_at_birth()` and the WHO birth-weight lines. `Pregnancy` reads its birth record
  through the reverse one-to-one (`birth`, `delivered_at`, `delivered_on`, `phase`, `postnatal_day`); its
  `gestational_age` is **frozen at the birth date** once a birth is recorded. Lists that show gestational age
  `select_related("birth_record")` (patient list prefetch, worklist, alerts, handover prefill, visits), so the
  query counts stayed fixed (the Phase 2 query-count tests caught three of them first).
- Every pregnancy payload adds `phase`, `delivered_at`, `postnatal_day`, `discharged_at`, `discharge_reason`,
  `discharge_note` (read-only). Every risk-assessment payload (staff and hers) adds a read-only `phase` at the reading's
  time (one query per response). **The risk engine is unchanged** (X3): postnatal readings are scored and alerted
  exactly like antenatal ones.
- `Pregnancy` gains `discharged_at`, `discharge_reason` (postnatal_care_completed / care_moved_elsewhere /
  lost_to_follow_up / pregnancy_loss / maternal_death / outcome_recorded / other), `discharged_by`, `discharge_note`
  (`patients.0032`).
- **`delivery.services.end_episode(pregnancy, status, reason, by, outcome_date, note)`**, one transaction: locks the
  pregnancy row; **409 `live_alerts` with their ids** while any alert is live; with a birth record the status must be
  delivered/stillbirth and the outcome date is the birth date; stamps the discharge; returns a hospital band (owned or
  lent to the hospital) through the existing `unassign_device` + an `unpaired` DeviceEvent + its notices resolved; an
  NGO band lent to her stays (the NGO's `return_due` task comes from its loan as before). Reminders and schedules stop
  by themselves (derived from status). `Alert.RESOLUTION_PREGNANCY_ENDED` stays unused.
- Used by `POST /api/pregnancies/{id}/discharge/` **and** by the existing `PATCH …/pregnancies/{id}/` whenever
  `status` leaves `active` (core reaches it through `importlib`) — **a deliberate live-portal behaviour change: the
  PATCH now answers 409 `live_alerts`** where it used to end the pregnancy silently. Re-opening with `status: active`
  clears the discharge stamp.
- **Gap 1 closed three ways:** the discharge refuses while an alert is live; a *new* alert is never raised on an ended
  episode (`alerts.services._episode_open`: a `FOR KEY SHARE` read of the pregnancy row before `_raise` and before a new
  source alert, which orders it against `end_episode`'s `FOR UPDATE` — the race either commits the alert first and the
  discharge sees it, or ends the episode first and no alert is raised; `raise_source_alert` returns `None` then, so an
  SOS still reaches its responders); and the escalation sweep skips any open alert of an ended pregnancy (logged).
- Her app: `/api/my-home/` after the birth shows `phase`, `postnatal_day`, the frozen gestational age, no pregnancy
  week/tips, and her next **postnatal** check-up; after her discharge it answers `enrolled: true, pregnancy: null,
  active_pregnancy: null, last_episode {…}` (a discharged woman used to look "not enrolled").
- Antenatal-only consumers check the phase: the WHO ANC schedule ends at the birth (`not_applicable`, and the
  overdue-contact SQL excludes born pregnancies); the four Phase 17 reminders become `not_applicable` after the birth
  (unless an action already closed them; their SQL excludes born pregnancies); the weekly AI care plan is no longer
  written after the birth (signal, sweep, retry and the `care_plan_missing` workflow); an antenatal visit after the
  birth is 409 `postnatal_phase`.

### 2. Birth record, newborns, postnatal visits and schedule, danger signs, FP counselling (C3)
- New app `modules/pregnancy/delivery` (label `delivery`): `BirthRecord` (one per pregnancy, the reverse accessor
  `pregnancy.birth_record`) and `Newborn` (one per baby, `order` 1–6) (`delivery.0001–0002`, RLS on each row's
  `organization_id`). The newborn is **not a patient** (no readings, risk or alerts).
- `PUT /api/pregnancies/{id}/birth-record/` creates (201) or corrects within **72 hours** (200; 409
  `birth_record_locked` after); babies are matched by `order` and **never removed** (400 `newborn_removed`); a birth
  cannot predate the pregnancy or a recorded postnatal visit. Strict input (unknown keys refused, nested too).
  Derived on read: gestational age at birth, `birth_weight_category` (WHO < 2500 / < 1500 / < 1000 g), `preterm`
  (< 37 weeks by dates), the display flag `blood_loss_500_ml_or_more` (WHO 2012 PPH line; the PPH diagnosis is the
  clinician's complication code).
- **Postnatal visit** = `ClinicalVisit(kind=pnc)` on the Phase 16 endpoint (`visits.0003`): uterus, lochia, perineum,
  breasts, breastfeeding, mood (`concern` = offer the screening), `newborn_checks` (per baby: weight, feeding, cord,
  jaundice, danger signs checked/found), `fp_counselling_done` + `fp_method_chosen` (a record of her choice, never a
  prescription; WHO FP handbook method list). Needs a recorded birth (409 `no_birth_record`), after it (400
  `before_birth`); antenatal measurements and the ANC checklist are refused on it, and postnatal findings on an
  antenatal visit. Its vitals go through the one reading path. Default contact number from the hours since the birth.
  Display prompts (never alerts): foul/heavy lochia, a soft or tender uterus, an infected wound, a red tender breast,
  mood concern, a newborn danger sign found.
- **WHO 2022 postnatal schedule** (`delivery/pnc_schedule.py`, pure, boundary-tested): within 24 h, 48–72 h, days 7–14,
  week 6 (days 35–42). `GET /api/pregnancies/{id}/pnc-schedule/` (staff) and her `GET /api/my-birth-record/` (date,
  mode, each baby's weight and outcome, her check-ups in English + Urdu, the next one).
- **Postnatal and newborn danger signs:** `symptoms/catalogue.py` is phase-aware (each sign carries `phases`);
  `GET /api/meta/danger-signs/?phase=antenatal|postnatal|newborn` (none = the antenatal list exactly as before). Seven
  postnatal signs of hers, twelve of her baby's. What she may report follows her phase (400 `sign_not_for_phase`); a
  baby's sign raises the symptom alert **on her pregnancy** worded "Newborn: …", and her advice speaks of the baby.
- `POST /api/pregnancies/{id}/discharge/` (clinicians) — see item 1.
- Care activity `postnatal_contact_due` (a contact due or overdue now; SQL tested against the rule on every boundary)
  and its `dashboard-kpis` count. Locked feature key `postnatal_care` (listed, never switchable); postnatal visits stay
  open when `antenatal_visits` is switched off (the visit views gate by the visit's kind).
- Reports: the executive report gains `births` (by mode, caesarean %, babies by outcome, low birth weight, PNC within
  24 h and at 48–72 h with denominators of births old enough to have had them); the ANC 4+/8+ indicators now count a
  delivery by its recorded birth (the episode no longer ends at the birth), legacy "delivered" rows by outcome date.

### 3. EPDS / PHQ-9 and the `mental_health` alert source (C4, X2), the depression-screen reminder
- New app `modules/pregnancy/mental_health` (label `mental_health`): `instruments.py` (item text, option scores,
  licence notices; EPDS items 3 and 5–10 reverse-scored; PHQ-9's unscored difficulty item), `MentalHealthScreening`
  (append-only: answers as option indexes, `total_score`, `self_harm_item_score`, phase at completion, mode
  interview/self, `client_id` replay) and `ScreeningFollowUp` (append-only) — `mental_health.0001–0002`, RLS, and the
  database refuses UPDATE (except `organization_id`, the transfer's move) and DELETE on both.
- **Self-harm answer above zero** (EPDS 10, PHQ-9 9), in either mode → `raise_source_alert(source="mental_health",
  level="high")` (`alerts.0009`). Its reason names what to do, never what she answered; **her family is never emailed**
  (`email_family` returns before any contact is looked at); her `/my-alerts` reads only "Your care team will contact
  you."; the staff email says "A mental-health screening answer needs a clinician's call today." without a name.
- **Totals** at or above the threshold (EPDS ≥ 13, PHQ-9 ≥ 10) raise no alert; a positive screen (threshold or
  self-harm answer) puts her on the care activity `mental_health_follow_up` until a clinician records a follow-up of
  **that** screening (`POST /api/mental-health-screenings/{id}/follow-ups/`); a later calm screen never clears it.
- Who sees what: clinicians only (`IsClinician`; the hospital administrator gets 403 and sees counts in the executive
  report, 1–4 shown as `"<5"`); her app shows her answers and the date (and, after a self-harm answer, the crisis
  text with her hospital's phone), never a score, threshold or label.
- Endpoints: `GET|POST /api/pregnancies/{id}/mental-health-screenings/`, `GET /api/mental-health-screenings/{id}/`,
  `POST …/follow-ups/`, `GET /api/meta/screening-instruments/` and `…/{epds|phq9}/?language=`, her
  `GET|POST /api/my-mental-health-screenings/`. Feature key `mental_health_screening` (her app's map also needs the
  new global rollout key `mental_health_self_screening`).
- **`epds_screen` reminder** (Phase 17's deferred row): due from booking in pregnancy and from **postnatal day 14**
  after the birth; a screening completed in the phase marks it done; a clinician may also record done / not indicated /
  declined / deferred (only actions of the current phase count; a postnatal deferral may pass the EDD). Care activity
  `epds_screen_due` (SQL agrees with the rule). The derived **`pnc_contact_due`** row joins the reminder list
  (`actions_allowed: false`, closed by a postnatal visit).

### 4. Printable antenatal card and discharge summary (C9)
- `reports/printouts.py` + `PatientPrintout` (`reports.0004–0005`, RLS), built by `enqueue()` task
  `reports.build_printout` (queue `default`, inline without a broker), rendered with `core/common/pdf.py` (DejaVu
  Sans), stored through `store_generated` as `MediaAsset(category=clinical_printout)` **with no patient on it**,
  expiring after `MOMCARE_PRINTOUT_HOURS` (24), downloaded as an attachment through the 5-minute signed link (mint
  audited).
- **Antenatal card:** hospital, name, DOB, masked national ID, MRN, blood group, dating, history flags and what was
  never asked, ANC visits (weight, BP, fundal height, FHR, urine protein), the WHO contacts, reminders done (Td doses,
  IFA, screens), latest Hb/glucose, emergency contacts. **Discharge summary:** the episode's end, birth, mode,
  gestational age, blood loss, attendant, complications, babies, postnatal contacts with family planning, care-plan
  medicines, the follow-up the clinician wrote. Both carry "not been reviewed by an obstetrician". **Screening answers
  are never printed.**
- Endpoints: staff `POST /api/pregnancies/{id}/printouts/`, `GET /api/printouts/{id}/`; hers `GET|POST
  /api/my-printouts/`, `GET /api/my-printouts/{id}/` (her antenatal card any time, her discharge summary once
  discharged; only the printouts she asked for). Feature key `printouts`.

### Also changed
- Transfers (design 4.2): `BirthRecord`, `Newborn`, `MentalHealthScreening`, `ScreeningFollowUp` in `_DENORMALISED`
  (moved by pregnancy); `PatientPrintout` in `KEPT_WITH_SENDER`; the sender's snapshot gains `births` (with babies) and
  the postnatal findings of visits, and **never** the screenings.
- Her data export gains `births` (as her app shows them), `postnatal_visits` and `mental_health_screenings` (her
  answers and dates only); `antenatal_visits` holds only antenatal visits now.
- Media: category `clinical_printout`, purpose `printout` (`media.0008`); not uploadable as a patient document, not in
  her document list.
- Validation rules (`GET /api/meta/validation-rules/` → `body_measures`): birth weight 300–6500 g, a baby's weight
  300–8000 g, estimated blood loss 0–5000 ml (plausibility, not clinical lines).
- Audit log PHI prefixes gain `/api/my-birth-record`, `/api/mental-health-screenings`,
  `/api/my-mental-health-screenings`, `/api/printouts`, `/api/my-printouts` (routes outside `/api/pregnancies`).
- `scripts/verify_rls.py` probes the five new tables and the screening tables' append-only trigger.

## Data model

| Table | Change | RLS | Transfer |
|---|---|---|---|
| `patients_pregnancy` | + `discharged_at`, `discharge_reason`, `discharged_by`, `discharge_note` | existing | — |
| `delivery_birthrecord` | new (one per pregnancy) | `organization_id` | moved |
| `delivery_newborn` | new (unique birth record + order) | `organization_id` | moved |
| `visits_clinicalvisit` | kind `pnc` + 9 postnatal columns | existing | moved |
| `mental_health_mentalhealthscreening` | new; append-only trigger (UPDATE only of `organization_id`) | `organization_id` | moved; never in the snapshot |
| `mental_health_screeningfollowup` | new; append-only trigger | `organization_id` | moved |
| `reports_patientprintout` | new | `organization_id` | kept with sender |
| `alerts_alert`, `reminders_clinicalreminderaction`, `media_mediaasset` | choice lists widened | existing | — |

## Endpoints

| Method | Path | Who |
|---|---|---|
| GET, PUT | `/api/pregnancies/{id}/birth-record/` | read: staff; write: clinicians, 72 h |
| GET | `/api/pregnancies/{id}/pnc-schedule/` | hospital staff |
| POST | `/api/pregnancies/{id}/discharge/` | clinicians |
| POST | `/api/pregnancies/{id}/visits/` with `kind: "pnc"` | clinicians |
| GET | `/api/my-birth-record/` | her (enrolled) |
| GET, POST | `/api/pregnancies/{id}/mental-health-screenings/` | clinicians |
| GET | `/api/mental-health-screenings/{id}/` | clinicians |
| POST | `/api/mental-health-screenings/{id}/follow-ups/` | clinicians |
| GET | `/api/meta/screening-instruments/`, `/api/meta/screening-instruments/{code}/` | any signed-in account |
| GET, POST | `/api/my-mental-health-screenings/` | her (enrolled) |
| POST | `/api/pregnancies/{id}/printouts/` | hospital staff |
| GET | `/api/printouts/{id}/` | hospital staff |
| GET, POST | `/api/my-printouts/`; GET `/api/my-printouts/{id}/` | her (enrolled) |
| (changed) | pregnancy PATCH (409 `live_alerts`), pregnancy and risk payloads (`phase`), `my-home`, `meta/danger-signs?phase=`, `my-symptoms`, reminders (`epds_screen`, `pnc_contact_due`), care activities (+3), `dashboard-kpis`, executive report, ANC indicators, `my-alerts` wording | — |

Postman: web `Delivery & Postnatal` (5), `Mental Health Screening` (4), `Printouts` (3), `Meta` (+3), descriptions of
Update Pregnancy, List Patients by Care Activity, Get Dashboard KPIs, List Reminders, Get Executive Report, Create
Pregnancy Visit, List Danger Signs; mobile `My Birth Record` (1), `My Screening` (2), `My Printouts` (3), `Meta` (+3),
descriptions of Get My Home, Create Symptom Report, List My Alerts. The mobile `My Data` and `My Sessions` folders stay
last (the latter signs her out). `chain_ids.py` saves `printout_id` and `my_printout_id`; the runner runs `Delivery &
Postnatal` and `Mental Health Screening` as the provider, `Printouts` as the nurse (the administrator's session is
signed out by the earlier Sessions folder) and the mobile `My Birth Record` as the seed's postnatal mother.
`seed_api_check` adds Saima Postnatal (`postnatal@apicheck.test`, birth 72 h ago, a live-born baby `newborn_id`, a
calm EPDS and one with an item-10 answer that raised the High alert — `screening_id`), Nadia Discharge (birth 40 days
ago, no live alert: `discharge_pregnancy_id`), `pnc_delivered_at` and `pnc_visited_at`.

## Builder's calls

1. **Phase is read through the reverse one-to-one `pregnancy.birth_record`**, cached per instance and
   `select_related` on lists — derived on read, never a column (X1). A core model reads a modules table only as a
   runtime attribute (no import), as `apps.get_model` lookups already do.
2. **Gestational age is frozen at the birth on every pregnancy payload and display**; the risk engine still computes
   its own gestational weeks from the EDD at the reading's date, unchanged (X3) — whether postnatal readings should be
   scored by the antenatal model stays §9's question.
3. **The PATCH path ends the episode with reason `outcome_recorded`** (it carries no reason) and answers 409
   `live_alerts` like the discharge (the design's deliberate behaviour change). Re-opening clears the stamp.
4. **No new alert on an ended episode**, by a key-share lock ordered against the discharge's row lock; an unreadable
   row counts as open (an alert is never silenced by a failed read); `raise_source_alert` returns `None` rather than
   raising, so an SOS at the moment of a discharge still reaches its responders. The sweep skips stranded open alerts
   of ended pregnancies (from before this rule) and logs their number; they stay visible for a clinician to resolve.
5. **With a birth recorded, the episode ends as delivered or stillbirth only**, on the birth date; without one, the
   clinician gives the status (and an optional outcome date, not in the future, not before the pregnancy).
6. **Discharge, birth record and postnatal visits are clinicians' (IsClinician)**, the hospital admin reads — the
   visits' line.
7. **A birth record needs at least one baby**; babies are matched by `order` and never removed; feeding and birth
   doses are refused for a baby not born alive (and cleared if the outcome is corrected). No gestational minimum for a
   birth (a clinician records a birth; a loss without a birth is a discharge reason).
8. **An early neonatal death after the 72-hour window cannot be recorded on the birth record** (deferred, below); the
   discharge note carries it meanwhile.
9. **Postnatal visits reuse the visits table and endpoint** (`kind: pnc`) and are gated by the locked
   `postnatal_care`, not `antenatal_visits`: the views gate by the visit's kind (list `?kind=pnc`, create with `kind:
   pnc`, detail by the stored kind). An antenatal visit after the birth is 409 `postnatal_phase`; one recorded before
   the birth time (late entry) is accepted.
10. **The postnatal status rule is ours** (labelled): WHO's windows; overdue until the next window opens; missed after
    it or once a later contact is done; week 6 = days 35–42 (both readings of "week 6" kept); hours from the recorded
    birth time. **A visit's default contact is the latest one whose window has opened** (a day-4 visit is a late second
    contact, not an early third -- postnatal visits are rarely early; the antenatal default of Phase 16 looks forward
    instead). The restricted-role exercise found the first rule's surprise: a visit at exactly 72 h became "days
    7–14".
11. **Newborn checks are a JSON list on the visit**, one per baby born alive, validated against her babies' ids and the
    newborn danger-sign codes; they never become a reading (the baby is not a patient).
12. **FP method requires the counselling flag**; the list is the WHO handbook's; MomCare never judges eligibility
    (MEC categories are not encoded).
13. **Danger signs are phase-aware with the antenatal list unchanged** when no phase is asked; signs common to both
    phases (fits, headache with blurred vision, fever, abdominal pain, fast breathing, feeling ill) carry both. After the
    birth she may report her postnatal and her baby's signs; before it only the antenatal list (400 otherwise).
14. **A newborn sign folds into her live symptom alert** (one live alert per source), its reason prefixed "Newborn:".
15. **Mental-health alert wording**: staff and the administrator at the top rung read "Mental-health screening: a
    clinician should call her today." — what to do, never what she answered; her app reads "Your care team will
    contact you."; the staff email names no patient and says only that a screening answer needs a call today.
16. **A positive screen = a self-harm answer above zero, or the total at the threshold**; it stays on
    `mental_health_follow_up` until a clinician records a follow-up of that screen (`ScreeningFollowUp`, an addition to
    the design: a stateless care activity that no action can clear would be noise, and clearing by time or by a later
    calm screen would silently drop an unanswered positive).
17. **Screenings are clinicians' only** (provider, nurse, care manager); the administrator sees counts, and in the
    executive report mental-health counts of 1–4 show as `"<5"` (the administrator is not her clinician; one woman in
    a small branch could be identified). Births are hospital figures and are not suppressed (as in Phase 12).
18. **Answers are stored as option indexes** in item order (scores derived from the instrument), so a later wording fix
    of an option never changes a stored score; PHQ-9's difficulty item is optional and unscored.
19. **Her self-screening is enforced server-side by the hospital switch only**; the global rollout key
    `mental_health_self_screening` decides only her app's `features` map (Phase 16 builder's call 8).
20. **The screen reminder runs once per phase**: from booking in pregnancy; from postnatal day 14 after the birth
    (ours: the "baby blues" usually pass within two weeks and the EPDS was validated around six weeks); a screening
    completed in the phase marks it done (the act itself, not a value), only the phase's own actions count, and a
    postnatal deferral may pass the EDD.
21. **`pnc_contact_due` is a derived, action-less row** on the reminder list (closed only by a postnatal visit): one
    reminder code cannot stand for four contacts with an append-only "latest action" state.
22. **The weekly AI care plan stops at the birth** (no postnatal plan in this phase); medicines and notes keep their
    plan; the `care_plan_missing` workflow no longer lists born pregnancies.
23. **The executive report's PNC denominators are the births old enough to have had the contact** (24 h / 72 h before
    now); births count by recorded birth time in the period.
24. **A discharge summary needs a birth or an ended episode** (staff, 409 `nothing_yet`); hers needs an ended episode
    (409 `not_discharged`); she sees only printouts she asked for; any staff role may print (design: "hospital staff
    (any role)").
25. **Printouts are attachments** (downloaded like exports), English only, and never carry screening answers.
26. **Her data export holds her screening answers and dates** (what her app shows her); the staff interpretation and
    follow-ups are not hers to see.
27. **PHQ-9 is English only in this phase** — the design said "PHQ-9 official Urdu translation", but the official file
    on phqscreeners.com could not be fetched from the build environment and a re-translation is not allowed
    (`language: ur` answers 400 `language_not_available`).
28. **The PDF stays English** after the spike (below).
29. **Plausibility limits** (not clinical lines): birth weight 300–6500 g, a baby at a postnatal visit 300–8000 g,
    blood loss 0–5000 ml, Apgar 0–10.
30. **Screenings and follow-ups are not in Django admin** (her most sensitive answers stay behind the clinicians-only
    API); birth records and newborns are, read-only.

## The Urdu PDF spike (X8, about an hour)

Run in the build scratchpad with an ephemeral `uv run --with uharfbuzz` (nothing added to the project) and Noto Naskh
Arabic (SIL OFL) fetched from Google Fonts; each variant rendered to a PDF and rasterised with pypdfium2 to look at.

| Variant | Result |
|---|---|
| DejaVu Sans (our embedded font), no shaping | Isolated letters, reversed order; **DejaVu lacks ہ ے ۔ (U+06C1, U+06D2, U+06D4)** — unusable for Urdu |
| Noto Naskh Arabic, no shaping | All glyphs present; letters unjoined and in left-to-right order — wrong |
| Noto Naskh + ReportLab 5.1.3's own HarfBuzz shaping (`uharfbuzz`, `style.shaping = 1`) | **Pure-Urdu paragraphs render correctly**: joined Naskh letters, right-to-left word order, correct wrapping over lines, ~5–10 ms a page |
| … with a Latin name or an MRN inside the Urdu line | Words in order, but punctuation around the Latin run misplaced — ReportLab's bidi needs `rlbidi`, which is not on the package index |
| … on some strings (e.g. the long sentence without its digits) | **ReportLab crashes** (`IndexError` in `textobject.setRise`) — reproducible, content-dependent |
| Text layer of the shaped PDF | Copy/search gives private-use code points (the text layer is not searchable or accessible) |

**Conclusion:** Urdu PDFs are feasible with ReportLab + `uharfbuzz` + Noto Naskh, but not safe to ship: a
content-dependent crash, broken mixed-script punctuation and an unusable text layer. Printouts stay English. The next
step, when Urdu printouts are prioritised: render the Urdu blocks with a shaping-capable engine (Pango/HarfBuzz via
WeasyPrint, or images through Pillow + libraqm) or wait for the ReportLab fix, and add Noto Naskh Arabic (OFL) to
`core/common/fonts/`.

## Deferred / not built in this phase

- **Urdu printouts** (spike above) and the **PHQ-9 official Urdu text** (to be transcribed from the official file);
  **EPDS Urdu** stays out until a published, validated translation is sourced.
- **Country crisis helplines** on her screen (Phase 20 CMS content); her hospital's phone until then.
- **Recording an early neonatal death after the 72-hour edit window** (a narrow, audited correction of one baby's
  outcome); the discharge note carries it meanwhile.
- **A postnatal care plan, postnatal tips and lactation nutrition requirements**: the weekly AI plan and the
  pregnancy tips stop at the birth; the Nutrition Score still uses the pregnancy requirements after the birth
  (labelled as such in Phase 14; lactation DRIs to be added with the obstetric/dietitian review).
- **A family view that hides mental-health alerts** (Phase 19 builds family access; the rule is set here: family never
  sees a `mental_health` alert and is never emailed for one).
- **Postnatal scoring questions** (§9): the unchanged engine scores postnatal readings; which Hb line applies after
  the birth is for the obstetric review.
- **The birth-plan facility on the antenatal card** (Phase 19, P3) — the card says so.
- **Moving birth records into the ANC/PNC indicators beyond 4+/8+ and the two PNC contacts** (e.g. facility births,
  skilled attendance) — the data now exists.
- Web/app UI (frontend repositories).

## Clinical sources

(The build environment had no network to WHO, NICE, ACOG, RCPsych or phqscreeners.com: every reference below is from
the master design's source register and the builder's knowledge, listed for the obstetric review's source check. The
instruments' item wording is reproduced from the published scales.)

- **WHO 2022** — *WHO recommendations on maternal and newborn care for a positive postnatal experience* (at least four
  postnatal contacts: within 24 h, 48–72 h, days 7–14, week 6; screening for postnatal depression with a validated
  instrument; newborn danger signs). CC BY-NC-SA 3.0 IGO: cited, our own wording.
- **WHO PCPNC 2015** — *Pregnancy, Childbirth, Postpartum and Newborn Care: a guide for essential practice*, 3rd ed.,
  section D (postpartum danger signs), sections J–K (newborn care, when to return); page codes to confirm.
  CC BY-NC-SA 3.0 IGO: our own wording for the new signs.
- **Young Infants Clinical Signs Study Group**, Lancet 2008;371:135–142 (the newborn danger signs WHO uses).
- **WHO 2012** — recommendations for the prevention and treatment of postpartum haemorrhage (≥ 500 ml in 24 h).
- **WHO** — low birth weight < 2500 g (ICD-10 P07), preterm < 37 completed weeks; **WHO 2017** recommendations on
  newborn health (vitamin K at birth); **Pakistan EPI** (BCG, OPV-0, hepatitis B at birth; document to confirm).
- **WHO MEC 5th ed. (2015)** and the **WHO/JHU Family Planning global handbook (2018)** — the method list.
- **EPDS** — Cox JL, Holden JM, Sagovsky R. *Br J Psychiatry* 1987;150:782–786. © Royal College of Psychiatrists;
  reproduction with the authors, title and source quoted (on every instrument payload); **commercial digital use to
  confirm with the copyright holder before go-live**. Threshold 13 (12/13).
- **PHQ-9** — Kroenke K, Spitzer RL, Williams JB. *J Gen Intern Med* 2001;16:606–613; Pfizer: "no permission required
  to reproduce, translate, display or distribute". Bands 5/10/15/20; follow-up at 10.
- **ACOG** Committee Opinion 757 (2018) and Clinical Practice Guideline No. 4 (2023) — perinatal depression screening
  timing (the reminder's antenatal and postnatal rows).
- **Not reviewed by an obstetrician, a paediatrician or a psychiatrist:** the postnatal status rule, the danger-sign
  lists and severities, the day-14 screening rule, the EPDS/PHQ-9 cut-offs (validated Pakistani cut-offs differ) and
  "any self-harm answer = High", the plausibility limits and the display prompts.

## Fault injection (each protection removed, its test seen failing, restored)

Each protection was removed in the working tree, its test run and seen failing, then restored and seen passing
(a script in the build scratchpad applied and reverted each edit):

1. `end_episode` without the live-alert check → `test_discharge_with_a_live_alert_is_409_and_changes_nothing`.
2. The pregnancy PATCH bypassing `end_episode` → the same test (its PATCH half).
3. `email_family` sending for a `mental_health` alert → `test_a_mental_health_alert_never_emails_her_family`.
4. `sync_alert_for` raising on an ended episode → `test_an_ended_episode_raises_and_climbs_no_alert`.
5. The sweep climbing an ended pregnancy's alert → the same test.
6. Her screening payload carrying `total_score` → `test_her_view_shows_answers_and_date_never_a_score`.
7. Screening views open to any staff role → `test_clinicians_only_and_another_hospital_gets_404`.
8. The birth-record view unscoped → `test_another_hospital_gets_404_never_403` **passed at first**: the record lookup
   is itself filtered by the caller's hospital (a second layer). With both layers removed the test fails; restored, it
   passes.
9. The postnatal-contact SQL ignoring a held contact → `test_the_care_activity_sql_agrees_with_the_rule`.
10. The screen SQL without the day-14 rule → `test_the_screen_care_activity_sql_agrees_with_the_rule`.
11. A baby's sign accepted before the birth → `test_a_newborn_sign_raises_a_symptom_alert_on_her_pregnancy`.
12. A recorded baby dropped by a correction; 13. the 72-hour lock removed →
    `test_corrected_within_72_hours_never_losing_a_baby` (each).
14. Her printouts not narrowed to her own requests → `test_tenancy_and_her_own_copies`.
15. Screenings left out of `_DENORMALISED` → `test_phase18_transfer.py` (and the coverage test).
16. Screenings copied into the sender's snapshot → `test_phase18_transfer.py`.
17. Screening answers printed on the antenatal card → `test_a_staff_antenatal_card_is_a_real_pdf_with_her_record`
    (the test reads the PDF's text with pypdfium2).
18. Her app wording a mental-health alert by its source → `test_a_self_harm_answer_raises_one_high_alert_in_either_mode`.
19. A postnatal visit allowed before any birth → `test_a_postnatal_visit_needs_a_birth_and_comes_after_it`.
20. The screening tables' append-only trigger not created (migration edited, `--create-db`) →
    `test_screenings_and_follow_ups_are_append_only_except_a_transfer_move`.

## Verification

- **Tests added: 105** -- `delivery/tests/test_phase18_birth_and_episode.py` (29: postnatal without ending, frozen
  gestational age, read/write roles, tenancy 404, 12 refused bodies, before-the-pregnancy, 72-hour corrections and no
  baby lost, stillbirth fields, the antenatal schedule/reminders/visit after the birth, postnatal readings scored and
  saying postnatal, discharge 409 with a live alert (endpoint and PATCH), band returned, discharge rules, the old
  PATCH through the service and re-opening, no alert and no climb on an ended episode, her birth record and home after
  the birth and after discharge, a fixed patient-list query count), `delivery/tests/test_phase18_postnatal.py` (43:
  15 window boundaries, done/later/ended, 10 default contact numbers, SQL = rule over 75 cases, the postnatal visit's
  rules, findings, babies, FP, flags and its one reading, 9 refused bodies, antenatal visits refusing postnatal
  findings, postnatal visits open with antenatal visits switched off, the care activity + count with a fixed query
  count, danger signs by phase, a baby's sign on her pregnancy), `mental_health/tests/test_phase18_screening.py` (23:
  EPDS/PHQ-9 scoring and bands, 7 refused answer lists, the alert in both modes and her neutral wording, **no family
  email** with a consented contact (and the control: a symptom alert does email), the staff email's words,
  clinicians only + audit row + tenancy, scoring on read, her view without a score, languages and licences, follow-up
  and the care activity, the screen reminder per phase, SQL = rule, replay, append-only trigger and tenant move, open
  episode only, data export, a fixed list query count), `reports/tests/test_phase18_printouts.py` (5: the antenatal
  card opened with pypdfium2 and read -- her name, BP, the review line, no screening; the discharge summary; tenancy and
  her own copies; expiry; the executive report's births and `"<5"`), `transfers/tests/test_phase18_transfer.py` (1:
  moved tables, the printout kept, the snapshot with births and without screenings), and 4 rows in the Phase 16
  feature-gate table.
- Existing tests changed only where the design changes a pinned fact: the locked-feature set (+`postnatal_care`), the
  dashboard-KPI shape (+3 keys), the reminder list (+`epds_screen`, +`pnc_contact_due`), the history-kept test resolves
  its first-visit alert before ending the pregnancy (the PATCH now answers 409 with a live alert), the executive
  report's query ceiling (+3: 40 -> 43), the seed's login set (+`postnatal_mother`).
- `uv run pytest -q -p no:cacheprovider` (after `--create-db`): **3324 passed, 5 skipped** (Phase 17: 3219 passed, 5
  skipped).
- `uv run ruff check .`: all checks passed; `ruff format` on the changed files; `uv run mypy momcare_platform`: no
  issues in 992 files; `uv run lint-imports`: 2 contracts kept; `makemigrations --check --dry-run`: no changes;
  `manage.py spectacular --validate --fail-on-warn`: 0 warnings.
- `uv run python scripts/verify_rls.py --fresh`: all checks passed (120 OK), including the new ones: the five tables
  scoped 0 / own 1, the screening and follow-up tables' UPDATE and DELETE refused even through the bypass, their tenant
  move allowed; the NGO-session check covers the new hospital tables automatically.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role): **528 ok; ERR only the
  three AI-without-key 503s**; every new request 2xx (web Delivery & Postnatal 5, Mental Health Screening 4, Printouts
  3, Meta +3; mobile My Birth Record 1, My Screening 2, My Printouts 3, Meta +3); the 4xx set (29) is the documented
  one; no traceback in the server log.
- Against a running server on the API-check database as the restricted role (`exercise18.py` in the build
  scratchpad): the postnatal mother's PNC schedule; a PHQ-9 interview with item 9 = 2 → 201 and a `mental_health`
  alert; the hospital admin reading screenings → 403; discharge with that live alert → 409 `live_alerts` (1 id); the
  old PATCH → 409; her alert history "Your care team will contact you."; resolve → discharge 200 (`delivered`, the
  birth date); her home `enrolled: true, pregnancy: null`; her discharge summary → 202 `ready`, downloaded as a 44 KB
  `%PDF-` attachment; a visit on the ended episode refused. This run found the default-contact surprise (builder's
  call 10), fixed before the final runs.
- Fault injection: the twenty protections listed above, each seen failing with the protection removed and passing
  restored.
