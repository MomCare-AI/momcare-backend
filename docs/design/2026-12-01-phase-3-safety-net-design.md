# Phase 3: Data bounds, clinical safety net and steady alerts (risk engine v2)

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-3-safety-net` (stacked on Phases 0–2)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 3" (decisions D3, D6, D7, D17, D19, D20; proposal P5). Plan: this document.

> **None of the thresholds, windows or timings in this phase has been reviewed by an obstetrician.**
> They come from the named sources below and from builder's calls marked as such. That review is
> required before real clinical use.

## Goal

The guideline safety net runs beside the model. The final risk is the higher of the two, and every High
names the reading and the rule behind it. Hospitals, branches and individual patients can move the
*normal* range (never the severe lines). Alerts become steady: they do not flap closed on one normal
reading, a late reading never closes a newer alert, and the review queue shows level *changes* only.

## What was built

### 1. `momcare_model/safety_net.py` (pure, framework-free)
- `PLATFORM_RULES`: one `MetricRule` per metric (systolic, diastolic, heart rate, respiratory rate,
  temperature °C, SpO2, hemoglobin, glucose fasting / 1 h post-meal / 2 h post-meal / random). Each holds
  the inclusive normal range (`None` = that side not checked), the severe lines with the source's own
  operator (`>=160` vs `>120`), the source keys per side, and notes. `SOURCES` holds the citations with
  their verification status (V-search / V-secondary / UNVERIFIED / builder's call), unchanged from the
  source check.
- `evaluate(values, gestational_weeks, bounds, carried_forward)` → `level` (None when nothing was
  checkable), per-metric `metrics`, `reasons` `[{metric, label, value, unit, band, level, rule, source,
  bound_source, carried_forward, measured_at?}]`, `checked`, `missing`, `completeness`
  (complete / partial / none).
- Overall: one High, or Medium on ≥2 *parameters*, is High; one Medium is Medium; else Low (MEOWS
  1 red / 2 yellow). Systolic + diastolic are one parameter (builder's call 4).
- Hemoglobin trimester rule from gestational weeks; temperature converted from the stored °F.
- `validate_custom_bounds()`: a custom range must check the same sides and sit inside the severe lines.
- `reference_table()` for `GET /api/meta/safety-thresholds/`.
- `momcare_model/flag_rate.py` + `manage.py safety_net_flag_rate --csv <path>` (section "Flag rate").
- Tests: `momcare_model/tests/test_safety_net.py` — 74 table-driven edge cases (every band edge, both
  sides, trimester boundaries, every glucose context) plus overall-rule, completeness, custom-bound and
  reference tests.

### 2. Readings
`VitalReading` gains `spo2`, `respiratory_rate` (net-only; the model is not retrained) and
`glucose_context` (`fasting` / `random` / `post_meal_1h` / `post_meal_2h` / `unknown`; blank when the
row has no glucose; defaults to `unknown` when glucose is sent without it; refused without glucose).
Plausibility limits in the one Phase 1 table (`VITAL_LIMITS`): SpO2 50–100 %, RR 4–60 /min, served by
`/api/meta/validation-rules/` with the `glucose_contexts` list. Found while testing: SpO2's `%` unit
broke Django's %-formatted min/max message (a 500 for SpO2 49) — `vital_range_message()` now escapes it.

### 3. Data bounds (D6, P5)
- `DataBound(organization, location?, patient?, metric, normal_min, normal_max, updated_by)` — at most
  one of location/patient (check constraint), one row per level per metric (three partial unique
  constraints). `organization` is always set: it is the RLS and scoping path.
- `DataBoundChange` — append-only history (level, location/patient, metric, old_min/max → new_min/max,
  reason, changed_by, changed_at). Read-only in Django admin.
- RLS fail-closed on both tables (`organization/0035_data_bound_row_level_security.py`), proven by
  `scripts/verify_rls.py` (unscoped 0 rows, scoped to hospital A its own 1).
- `vitals/bounds.py`: `effective_bounds()` (patient → location → organization → platform, with
  `source_level` and `is_custom`), `update_bounds()` (validate every item first, all-or-nothing, history
  only for real changes; both nulls = reset).

### 4. Fusion in `reassess_risk(pregnancy, reading)`
- Scores **the reading just saved** (the `post_save` signal passes it). Called without one (re-score on
  demand) it scores the latest by `recorded_at`.
- Model inputs: the reading's values; **age from her date of birth** at the reading date (the reading's
  own `age` only when no DOB, recorded as `inputs_used.age.source = "reading"`); **hemoglobin and glucose
  carried forward** from the latest earlier test when the reading has none.
- Net: same values (+ SpO2, RR, glucose context) against the effective bounds and the trimester at the
  reading date.
- `final_risk_level = max(model_level, safety_net_level)`; `model_level` = model after Africa+Medium→High
  (`risk_level` keeps the raw answer; blank if the model could not score). `final_source` =
  model / safety_net / both. Stored: `safety_net_level`, `safety_net_reasons`, `safety_net_metrics`,
  `bounds_snapshot`, `completeness`, `missing_metrics`, `inputs_used` (carried values with value,
  measured_at, reading id; age and its source; gestational weeks), `level_changed`.
- Confidence gate unchanged (`flagged_for_review`), never changes the final level.
- Neither side able to judge → no row (never a default Low).
- `current_risk()` and the patient-list/KPI "latest" are now the latest reading in clinical time
  (`reading__recorded_at`), so a late backdated reading does not become "current".
- `level_changed` compares with the assessment standing at that reading's moment;
  `Patient.last_risk_change_at` records the newest change.

### 5. Alerts
- `Alert.source` (vitals / symptom / lab / sos), `assessment` nullable for non-vitals, one live alert per
  pregnancy **per source** (constraint `one_live_alert_per_pregnancy_source`). Only vitals alerts follow
  scoring; others are never touched by `sync_alert_for` (raising them is Phases 8/10).
- `AlertEvent.reading` + `AlertEvent.rule`: raise, worsen and recovery events name the reading and rule.
  `Alert.reasons` now read "Systolic blood pressure: 165 mmHg (Systolic blood pressure >= 160 mmHg)".
- Medium alerts climb on the existing 60/180-minute ladder (High 5/15), unchanged.
- **Steady alerts (D17):** `Alert.last_trigger_recorded_at` = newest abnormal reading. Recovery needs
  ≥6 Low assessments recorded after it **and** ≥30 minutes between it and the newest of them; any
  abnormal reading moves it forward (restarting the count). A reading older than it can never close
  the alert. A clinician can still resolve at any time.
- **Queue shows changes:** `?workflow=risk_review` / `low_confidence`, their dashboard counts and the
  row flags count only `level_changed` assessments; `GET …/risk/?level_changed=true` matches. Every row
  is still stored. **Unseen Readings** now keys off `Patient.last_risk_change_at`.

### 6. 48-hour watch (MC-013)
Resolving an alert (clinician) sets `Pregnancy.watch_until = resolved_at + 48 h`. While it runs, any
safety-net breach measured on the reading (or carried from a test taken after the watch began) raises
or sharpens the vitals alert to **High**, notifies tier 1 **and** tier 2 at once (the alert then sits at
tier 2, next rung the administrator), and the raise event starts "48-hour watch:". The watch never
changes the assessment's risk level. It ends when the clock passes `watch_until` (`on_watch`; exposed on
the pregnancy serializer as `watch_until` / `on_watch`).

### 7. Onboarding (D20)
`POST /api/patients/` (incl. the join-request approval save) now **requires `date_of_birth`**, and
`first_visit_labs = {hemoglobin, blood_glucose, glucose_context, measured_at?}` **whenever `pregnancy`
is sent** (400 under `first_visit_labs` without it, and 400 if sent without a pregnancy). The labs are
stored as the pregnancy's **first `VitalReading`** (`source=manual`, `recorded_by` = the onboarding
user), scored like any reading, and become the first carried-forward values (builder's call 10).

### 8. Mobile `Get My Risk`
Adds `final_risk_level` and `reason` (one plain sentence from the net's worst reasons, e.g. "Your blood
pressure is very high.", or "Your readings together need a closer look by your care team." when the
model alone raised it); each history item carries its own `reason`. `contact_care_team` stays true for
High. No rule, threshold, source, bound, model level or confidence reaches her.

## Endpoints

| Method | Path | Who | Notes |
|---|---|---|---|
| GET | `/api/data-bounds/` `?patient=` / `?location=` | any hospital staff | effective bounds, `source_level`, `is_custom` |
| PUT | `/api/data-bounds/organization/` | hospital_admin | `{bounds:[{metric,normal_min,normal_max}], reason}` |
| PUT | `/api/data-bounds/locations/{id}/` | hospital_admin or that location's manager | same body |
| PUT | `/api/data-bounds/patients/{id}/` | provider / nurse / care_manager / hospital_admin | same body |
| GET | `/api/data-bounds/history/` `?patient=&location=&metric=&level=` | any hospital staff | paginated, newest first |
| GET | `/api/meta/safety-thresholds/` | public (meta) | platform table + sources + disclaimer |
| changed | `POST …/readings/`, `GET …/risk/`, `/api/alerts/…`, `/api/patients/` (POST), `…/my-risk/` | — | new fields as above |

Cross-tenant location/patient is 404 (never 403); a wrong role is 403.

**Frontend contract changes:** onboarding needs `date_of_birth` and `first_visit_labs` with a pregnancy;
readings accept `spo2`, `respiratory_rate`, `glucose_context` (the web's `vitalLimits.ts` should gain
SpO2 50–100 and RR 4–60; it is in the read-only frontend repo, not changed here); risk responses carry the
fusion fields; alerts carry `source`, `raised_during_watch`, events carry `reading`/`rule`; pregnancies
carry `watch_until`/`on_watch`; my-risk carries `reason`. All in Postman (web `Data Bounds` folder, `Readings &
Risk`, `Patients`, `Alerts`; mobile `My Readings`).

## Builder's calls

1. **Diastolic severe line ≥110** per ACOG PB 222 (BP follows WHO/ACOG). MEOWS and MERC call >100 red,
   so 101–109 is Medium here but High there — **recorded for obstetrician review**; the conservative
   alternative is High at >100.
2. **(Superseded 21 Dec 2026: ≤56 is now Medium, see the revision below.)** **Diastolic low side not checked** — no published line (MEOWS/MERC/ACOG); low systolic already
   catches hypotension. The custom-bound API refuses a diastolic `normal_min`.
3. **Glucose by context.** Fasting bands (70–91 / 92–125 / ≥126) only for `fasting`; `random` and
   `unknown` use the random bands (normal 70–139, Medium 140–199, High ≥200); 1 h post-meal 70–139 /
   140–199 / ≥200; 2 h post-meal 70–119 / 120–199 / ≥200. The Medium lines are ADA 2026 *treatment
   targets* (labelled "above target"); ≥200 rests on the UNVERIFIED WHO random/2-h ≥11.1 mmol/L. Low side
   (<54 High, 54–69 Medium, ADA) for every context.
4. **Systolic and diastolic count as one parameter** for "Medium on two or more = High": ACOG grades
   hypertension by either number, so 145/95 is one non-severe finding (Medium), not two (High). MEOWS
   charts list them separately — flagged for obstetrician review.
5. **Edges:** heart rate 100 is Normal (tachycardia >100); temperature 38.0 °C exactly is Normal (">38") **(superseded 21 Dec 2026: 38.0 °C is High, see the revision below)**.
   Normal ranges are inclusive; where a source says "≥140", the platform normal max is 139, so a
   fractional 139.5 counts Medium (the conservative side). Severe lines keep the source's exact operator.
6. **Hemoglobin:** trimester from completed weeks, T2 = 14+0–27+6 (conventional boundaries); unknown
   gestational age uses 11.0 (more sensitive); no altitude/smoking adjustment; high side not checked **(superseded 21 Dec 2026: above 16.0 is Medium)**. A
   custom hemoglobin bound applies in every trimester. The effective-bounds API shows the platform default
   for her *current* trimester; scoring uses the trimester at the reading's date.
7. **Sustained normal = 30 minutes AND at least 6 consecutive Low assessments** after the newest abnormal
   reading (longer than the 15–20 min the sources use to *confirm* an abnormal value, so closing is
   stricter than opening), or a clinician resolves it.
8. **Carry-forward:** hemoglobin until the next test, within the same pregnancy (D7); glucose 7 days; a
   glucose < 70 never beyond 24 h. Only the *latest* earlier test is considered: when it is out of its
   window nothing is carried (an older test it superseded is never used instead).
9. **A carried value a clinician already handled does not re-raise.** After a clinician resolves a vitals
   alert, a new alert needs a breach measured on the reading, a carried value measured after the
   resolution, or the model's own Medium/High (during the 48 h watch, only if worse than what was
   resolved). Without this, a standing anaemia would re-raise on every band window forever. (The research
   file's narrower proposal — "a carried glucose cannot create a new High after 24 h" — is replaced by
   this general rule.)
10. **First-visit labs are a `VitalReading`, not a baseline table:** one place for every measured value,
    found by the same carry-forward query as any later lab, shown in her reading history and scored on
    save. They are required only when onboarding opens a pregnancy (a reading belongs to a pregnancy);
    "Open New Pregnancy" for an existing patient does not require them yet (deferred).
11. **Data-bound reset deletes the override row** (configuration, not a clinical record); the append-only
    history keeps it. Identical values write no history row. One refused item refuses the whole request.
12. **Late (backdated) readings may raise or sharpen an alert** (fail-safe: late data is still a clinical
    event) **but never close one**, and an alert is repointed only to a reading at least as new as the one
    it shows.
13. **`level_changed`** is computed against the assessment standing at the reading's own moment; the first
    assessment of a pregnancy counts as a change; the column defaults to True so a row of unknown history is
    shown for review rather than hidden. Existing rows were backfilled from `previous_risk_level`.
14. **Watch alerts** sit at tier 2 after notifying tiers 1 and 2, so the High ladder's next rung (admin at
    15 min) still applies. A watch breach is a *net* breach (model-only verdicts follow the normal rules).
15. Plausibility (not clinical): SpO2 50–100 %, respiratory rate 4–60 /min.
16. `GET /api/meta/safety-thresholds/` is public like the rest of `/api/meta/` (guideline data, no PHI).
17. Data-bound endpoints scope patients by organization, like every patient endpoint (staff are not
    location-restricted for patients today).
18. `RiskAssessment.risk_level` may be blank when the model cannot score (net-only row);
    `Alert.reasons` uses the net's reasons, falling back to the old categories for older rows.

## Deferred / not built in this phase

- **Flag rate on the model's own 1,052-row test set and its train set:** the CSVs
  (`momcare_model/data/*.csv`) were never committed and are not obtainable from this session; measured on
  the public UCI dataset instead (below). Run `manage.py safety_net_flag_rate --csv` on them.
- **Source check against the PDFs:** every value came through search extracts (see the status column);
  nobody has opened the PDFs. The UNVERIFIED list below must be checked first.
- Raising symptom / lab / SOS alerts (only the `source` field, nullable assessment and per-source
  constraint exist; Phases 8 and 10).
- Bounds supplied during onboarding (roadmap item 5's "Patient onboarding may include bounds"); the
  patient bounds endpoint is called after onboarding instead.
- First-visit labs on "Open New Pregnancy" (`POST /api/patients/{id}/pregnancies/`).
- An `on_oxygen` flag for SpO2 (MERC's line is for room air); Hb altitude/smoking adjustment; per-country
  units (mmol/L, g/L — D23).
- Device-supplied stress/activity scores arrive in Phase 5 (the fields already exist and are accepted).
- The web `vitalLimits.ts` mirror for SpO2/RR (frontend repo).

## Clinical sources

### Source keys (copied from the Phase 3 source check, 1 Dec 2026; status labels unchanged)

Labels: **V-search** — the value appeared in a search extract quoting the named document; **V-secondary** — confirmed only by a secondary summary; **UNVERIFIED** — standard knowledge, not seen in an extract. No PDF was opened (direct fetches were blocked).

- **[MEOWS]** Friedman AM, Campbell ML, Kline CR, Wiesner S, D'Alton ME, Shields LE. *Implementing obstetric early warning systems.* AJP Rep 2018;8(2):e79–e84. doi:10.1055/s-0038-1641569. **Table 1** (MEOWS). The table cites ref. 12 = Singh 2012 (**[SINGH]**), the CEMACH-recommended MEOWS. This is the "Friedman 2018" the v5 design means. It is an SMFM 2017 session paper in *AJP Reports*, **not** *Obstet Gynecol Clin North Am*. V-search.
- **[MERC]** Mhyre JM, D'Oria R, Hameed AB, et al. *The maternal early warning criteria: a proposal from the National Partnership for Maternal Safety.* Obstet Gynecol 2014;124(4):782–786. doi:10.1097/AOG.0000000000000480. Values are confirmed through Friedman 2018 **Table 2**, which reproduces them. V-search; the original table was not opened.
- **[MEWT]** Shields LE, Wiesner S, Klein C, et al. *Use of Maternal Early Warning Trigger tool reduces maternal morbidity.* Am J Obstet Gynecol 2016;214(4):527.e1–6. doi:10.1016/j.ajog.2016.01.154. Values are confirmed through Friedman 2018 **Table 3** (yellow triggers only). That table's note says abnormal vitals must be **sustained ≥20 min** to count as triggers. V-search.
- **[SINGH]** Singh S, McGlennan A, England A, Simons R. *A validation study of the CEMACH recommended modified early obstetric warning system (MEOWS).* Anaesthesia 2012;67(1):12–18. doi:10.1111/j.1365-2044.2011.06896.x. Its trigger rule is 1 red or 2 yellow. Only the abstract was seen, and it says "adjustment of the trigger parameters may improve PPV".
- **[ACOG222]** ACOG Practice Bulletin No. 222, *Gestational Hypertension and Preeclampsia.* Obstet Gynecol 2020;135(6):e237–e260 (PubMed 32443079). The 140/90, 160/110, "minutes" confirmation and ≥15-min treatment rule were confirmed through PubMed and AAFP summaries. V-search/V-secondary.
- **[WHO-HTN]** *WHO recommendations: drug treatment for severe hypertension in pregnancy*, 2018 (ISBN 9789241550437), which replaced the 2011 pre-eclampsia recommendation on severe hypertension. The search confirmed the document but **did not show WHO's own numeric ≥160/≥110 definition**, so that number is UNVERIFIED. The ≥160/110 value rests on [ACOG222].
- **[WHO-HB24]** WHO. *Guideline on haemoglobin cutoffs to define anaemia in individuals and populations.* Geneva, 2024. ISBN 978-92-4-008854-2. **Table 3** "Haemoglobin cutoffs to define anaemia severity in individuals" (NCBI Bookshelf NBK602183). V-search for the T2 row. T1 is V-search; T3 = T1 is V-secondary.
- **[WHO-HB11]** WHO. *Haemoglobin concentrations for the diagnosis of anaemia and assessment of severity.* VMNIS, WHO/NMH/NHD/MNM/11.1, 2011. Table 1 (pregnant women row). V-search via a reproduction; the official PDF was not opened.
- **[WHO-GDM13]** WHO. *Diagnostic criteria and classification of hyperglycaemia first detected in pregnancy.* WHO/NMH/MND/13.2, 2013 (adopts IADPSG). V-search from the iris.who.int text extract: GDM is 1+ of fasting 5.1–6.9 mmol/L, 1-h ≥10.0, or 2-h 8.5–11.0. Diabetes in pregnancy is fasting ≥7.0 mmol/L (126 mg/dL). The **2-h ≥11.1 and random ≥11.1 with symptoms** criteria for diabetes in pregnancy (from WHO 2006) are **UNVERIFIED this session** (standard knowledge, not seen in an extract).
- **[ADA6]** ADA. *6. Glycemic Goals, Hypoglycemia, and Hyperglycemic Crises: Standards of Care in Diabetes—2026.* Diabetes Care 2026;49(Suppl 1). doi:10.2337/dc26-S006. Hypoglycaemia Level 1 is <70 and ≥54 mg/dL; Level 2 is <54 mg/dL. These are confirmed only for the **2025** Table 6.4 (via secondary notes; doi:10.2337/dc25-S006). The 2026 table is UNVERIFIED but not known to have changed.
- **[ADA15]** ADA. *15. Management of Diabetes in Pregnancy: Standards of Care in Diabetes—2026.* Diabetes Care 2026;49(Suppl 1):S321–S338. doi:10.2337/dc26-S015. Pregnancy targets are fasting <95, 1-h post-meal <140 and 2-h <120 mg/dL, and both fasting and post-meal glucose should be monitored. V-secondary only.


### Verified final table

| Vital | High (low side) | Medium (low side) | Normal | Medium (high side) | High (high side) |
|---|---|---|---|---|---|
| Systolic BP mmHg | <90 [MEOWS red; MERC] | 90–99 [MEOWS yellow 90–100] | 100–139 | 140–159 [ACOG222 ≥140] | ≥160 [ACOG222 severe; MEOWS red >160; MERC >160] |
| Diastolic BP mmHg | **no published line**: not checked | **no published line**: not checked | <90 | 90–109 [ACOG222 ≥90] | ≥110 [ACOG222 severe] (**see conflict D**) |
| Heart rate /min | <40 [MEOWS red] | 40–49 [MEOWS yellow 40–50] | 50–100 | 101–120 [MEOWS yellow 100–120] | >120 [MEOWS red; MERC >120] |
| Resp. rate /min | <10 [MEOWS red; MERC] | **no published yellow**: none | 10–20 | 21–30 [MEOWS yellow] | >30 [MEOWS red; MERC] |
| Temperature °C | <35 [MEOWS red] | 35.0–35.9 [MEOWS yellow 35–36] | 36.0–38.0 | **no published yellow** in Friedman Table 1: none | >38 [MEOWS red] |
| SpO2 % | <95 [MEOWS red; MERC "<95 room air, sea level"] | **no published yellow**: none | ≥95 | n/a | n/a |
| Hb g/dL, T1 & T3 | <7.0 [WHO-HB24 severe] | 7.0–10.9 [mild 10.0–10.9 + moderate 7.0–9.9] | ≥11.0 | **no published line**: not checked | not checked |
| Hb g/dL, T2 | <7.0 [WHO-HB24 severe] | 7.0–10.4 [mild 9.5–10.4 + moderate 7.0–9.4] | ≥10.5 | not checked | not checked |
| Glucose mg/dL, fasting | <54 [ADA6 L2] | 54–69 [ADA6 L1] | 70–91 | 92–125 [WHO-GDM13 GDM] | ≥126 [WHO-GDM13 diabetes in pregnancy] |
| Glucose, post-meal / random | <54 | 54–69 | see §3 | see §3 | see §3 |

Notes carried from the source check: systolic Medium starts at 140 (ACOG/WHO, not MEOWS's 150); MEOWS's
overlapping cut points read as HR 100 Normal; diastolic ≥110 vs MEOWS/MERC >100 (builder's call 1);
no published low-side diastolic, low-side RR Medium, high-side temperature Medium or SpO2 Medium;
hemoglobin and glucose have no high side except fasting glucose ≥126; WHO calls Hb 7.0–9.9 "moderate" and
it maps to Medium (only "severe" is High); the MEOWS thresholds are expert consensus (Singh 2012 found a
low PPV). Hemoglobin T2 moderate is 70–94 g/L per WHO 2024 Table 3 (Guideline Central's 70–99 looks like a
transcription error).

The values in code (`momcare_model/safety_net.py`) match this table, with glucose post-meal/random bands
per builder's call 3.

### References (URLs from search results; none could be opened directly, see top)
1. Friedman AM et al. AJP Rep 2018;8(2):e79–e84. https://pmc.ncbi.nlm.nih.gov/articles/PMC5910060 ;
   https://www.thieme-connect.com/products/ejournals/html/10.1055/s-0038-1641569 (Tables 1–4). V-search.
2. Mhyre JM et al. Obstet Gynecol 2014;124(4):782–786. https://pubmed.ncbi.nlm.nih.gov/25198266/ ; full text
   https://www.mombaby.org/wp-content/uploads/2021/07/The-Maternal-Early-Warning-Criteria_A-Proposal-From-the-National-Partnership-for-Maternal-Safety.pdf
   (fetch blocked). The values come through ref 1, Table 2. Oliguria <35 mL/h for ≥2 h is V-search.
3. Shields LE et al. Am J Obstet Gynecol 2016;214(4):527.e1–6. PMID 26924745. MEWT red values are UNVERIFIED.
4. Singh S et al. Anaesthesia 2012;67(1):12–18. doi:10.1111/j.1365-2044.2011.06896.x (abstract only).
5. CRICO/Harvard Risk Management Foundation, OB Guideline 30 MEWS (2015/2022/2026 versions), an institutional variant:
   https://www.rmf.harvard.edu/-/media/Files/_Global/KC/PDFs/Guidelines/crico_ob_mews.pdf (fetch blocked).
6. ACOG Practice Bulletin 222, Obstet Gynecol 2020;135(6):e237–e260. https://pubmed.ncbi.nlm.nih.gov/32443079/ ;
   AAFP summary https://www.aafp.org/pubs/afp/issues/2019/1115/p649.html.
7. WHO 2018, Drug treatment for severe hypertension in pregnancy. https://www.who.int/publications/i/item/9789241550437
   (numeric definition UNVERIFIED).
8. WHO 2024, Guideline on haemoglobin cutoffs… ISBN 978-92-4-008854-2.
   https://www.who.int/publications-detail-redirect/9789240088542 ;
   Table 3: https://www.ncbi.nlm.nih.gov/books/NBK602183/table/fm-ch1.tab2/ ;
   PDF https://iris.who.int/server/api/core/bitstreams/f9f74397-1440-478d-a63c-26f29a01552f/content ;
   Indian Pediatrics summary https://indianpediatrics.net/july2024/671.pdf.
9. Braat S et al. Lancet Haematol 2024 (Hb thresholds). https://pubmed.ncbi.nlm.nih.gov/38432242/.
10. WHO 2011 VMNIS, WHO/NMH/NHD/MNM/11.1. https://www.who.int/publications/i/item/WHO-nMH-NHD-MNM-11.1.
11. WHO 2013, WHO/NMH/MND/13.2. https://www.who.int/publications/i/item/WHO-NMH-MND-13.2 ;
    text https://iris.who.int/server/api/core/bitstreams/612e0faa-04b5-4984-abcb-5fe3b1703677/content ;
    PAHO guide https://www.paho.org/hq/dmdocuments/2015/guide-who-hyperglycaemia-pregnancy.pdf.
12. ADA Standards of Care 2026, Section 6, doi:10.2337/dc26-S006 (2025 version: https://pubmed.ncbi.nlm.nih.gov/39651981/).
    Level 1/2 hypoglycaemia is V-secondary.
13. ADA Standards of Care 2026, Section 15, Diabetes Care 2026;49(Suppl 1):S321–S338, doi:10.2337/dc26-S015.
    The 95/140/120 targets are V-secondary (https://www.iatrox.com/clinical-guidance/us/diabetes-in-pregnancy).

**Still UNVERIFIED (open these PDFs first):**
- The Mhyre original table.
- MEWT red triggers.
- The WHO numeric severe-hypertension definition.
- WHO 2006/2013: 2-h ≥200 and random ≥200 with symptoms.
- The ADA 2026 Table 6.4 wording.
- The ADA 2026 Section 15 target wording.
- Local CEMACH temperature yellow 38–39.
- Whether WHO-HB24 explicitly sets T3 equal to T1.

## Flag rate (roadmap item 11)

**What data.** The model's own train/validation/test CSVs are not in the repository (`.gitignore`:
"per-patient vitals, never committed"; `metadata.json` records only the accuracy and confusion matrix) and
could not be obtained. The UCI site (`archive.ics.uci.edu`, dataset 863) was refused by this session's
network proxy (403). The **public UCI "Maternal Health Risk" dataset** was obtained from three independent
GitHub mirrors (LinkedInLearning/data-centric-ai-4516168, Peco602/maternal-health-risk,
Niketkumardheeryan/ML-CaPsule), which agree row for row (1,014 rows; SHA-256 of the copy used
`0001959e…eaf5`). It has age, SBP, DBP, blood sugar (mmol/L, converted ×18.016), temperature (°F), heart
rate and a risk label — **no hemoglobin, SpO2 or respiratory rate, and no glucose timing**, so glucose is
scored with the random bands. It is the public dataset collected in Bangladesh (Ahmed & Kashem 2020), not
MomCare's test set, and is enriched for risk (labels: 272 high, 336 mid, 406 low).

**Result** (`manage.py safety_net_flag_rate --csv …`, run 1 Dec 2026):

| Rows | Low | Medium | High | Flagged (Medium + High) |
|---|---|---|---|---|
| 1,014 (all) | 298 (29.4%) | 292 (28.8%) | 424 (41.8%) | **70.6%** |
| 452 (duplicates removed) | 128 (28.3%) | 144 (31.9%) | 180 (39.8%) | **71.7%** |

What drives it (all 1,014 rows; a row can have several): diastolic 90–109 → Medium 276; random glucose
140–199 → Medium 214; temperature > 38 °C → High 177; systolic 90–99 → Medium 168; random glucose ≥ 200 →
High 154; systolic 140–159 → Medium 120; systolic < 90 → High 84; systolic ≥ 160 → High 10; HR < 40 → High 2.

By the dataset's own label: of rows labelled *high risk*, the net calls 217/272 High and only 7 Low; of
rows labelled *low risk*, it flags 245/406 (154 Medium, 91 High).

**Reading it honestly.** 70% is below the ~85% that sank the September rules engine but still very high,
and on this dataset Medium alerts would fire for most readings. The drivers are the lines most worth an
obstetrician's look: diastolic 90–109, random glucose ≥140 (an ADA *treatment target* used as a line), and
systolic 90–99 (MEOWS yellow). This dataset is not MomCare's population or device data, has no glucose
timing (every value scored as random) and is risk-enriched, so the real rate on band data will differ —
**the measurement on the model's own test set is still owed before the net is switched on for real
patients**, and this table is the evidence to show the user first.

## Verification

Final run, 1 Dec 2026:

- `uv run pytest -q -p no:cacheprovider --create-db` → **2045 passed, 5 skipped** (2:48). New test
  files: `momcare_model/tests/test_safety_net.py` (112 cases) and `test_flag_rate.py` (2),
  `vitals/tests/test_phase3_risk_engine.py` (16), `vitals/tests/api/test_phase3_api.py` (42),
  `alerts/tests/test_phase3_alerts.py` (20), plus one new unseen-readings test.
- `ruff check .` clean; `ruff format` clean on every changed file; `mypy momcare_platform` no issues;
  `lint-imports` 2 contracts kept; `makemigrations --check --dry-run` no changes.
- `scripts/verify_rls.py`: all checks pass, including `monitoring_databound` and
  `monitoring_databoundchange` (unscoped 0, scoped to hospital A only its own row).
- **Against a running server:** `scripts/api_check/full_local.sh --show-errors` (fresh database,
  `runserver`, newman, both collections): every new request answers 2xx — the six Data Bounds requests,
  Get Safety Net Reference, both Record a Reading examples (with SpO2/RR/glucose context), Onboard Patient
  with `first_visit_labs`, Resolve Alert, Get My Risk. The only `ERR` lines are the three AI-without-key
  503s; the remaining 4xx are the pre-existing ones documented in `scripts/api_check/README.md` (plus
  Update Patient / Update My Profile / Send Request to Hospital, which answered the same 400s before this
  phase).

**Tests changed on purpose** (the contract changed): onboarding tests add a date of birth and, with a
pregnancy, first-visit labs (`momcare_platform/conftest.py::with_onboarding_defaults`); alert tests move
readings forward in clinical time and recover with sustained normal readings; alert reasons now name the
guideline rule; unseen-readings tests use `last_risk_change_at`; the validation-rules table test includes
SpO2/RR.

**Fault injection** (each protection removed, its test seen to fail, restored, seen to pass):
severe-line validation of custom bounds; patient bounds scoped to the caller's hospital (404); location
bounds limited to admin or that location's manager; patients refused by the bounds endpoints; an older
reading never closing a newer alert; sustained normal needing 6 readings; and needing 30 minutes; a low
glucose never carried past 24 h; a handled carried value not re-raising; the watch notifying tiers 1 and 2
together; the review queue listing only level changes; my-risk hiding staff-side rule data; the SpO2 `%`
escape (400, not 500). RLS by `verify_rls.py`.

## Rollout guard: strict onboarding (added before merge)

The portal's onboarding form (`momcare_web`, `dashboard/patients/new/page.tsx`) treats the date
of birth as optional and does not send `first_visit_labs` yet. Making both compulsory on the live
API would break onboarding on the demo the week of 7 Dec. **Builder's call:**
`MOMCARE_STRICT_ONBOARDING` (env `DJANGO_MOMCARE_STRICT_ONBOARDING`) enforces both; it is **on by
default** (local, tests, CI) and **off by default in `config/settings/production.py`**. With it
off, a patient onboarded without them simply has no carried-forward Hb/glucose (`completeness =
partial`, never assumed normal) and her age falls back to the reading's `age`. Turn it on on
Railway (`DJANGO_MOMCARE_STRICT_ONBOARDING=true` on `web`) once the portal sends both fields.
Tests: `test_with_strict_onboarding_off_dob_and_labs_are_optional`,
`test_strict_onboarding_is_off_in_production_until_the_portal_sends_the_fields`.

## Revision, 21 Dec 2026: the gaps a teammate found

A teammate entered a high haemoglobin and the system answered as if it were normal. A full audit of the
net, the labels and the model then found these gaps; each is fixed, with a test that fails without the fix
(`momcare_model/tests/test_safety_net.py`, `test_clinical_categories.py`, `test_predict.py`,
`modules/pregnancy/vitals/tests/api/test_risk_engine_gaps.py`). Sources were read at source where marked.

| Gap (before) | Now | Source |
|---|---|---|
| Hb had no high side: 25 g/dL was Low risk, label "Normal" | > 16.0 g/dL is **Medium** in every trimester (no High: no source draws a severe high line) | WHO 2016 polycythaemia criterion for women, Hb > 16.0 g/dL (Arber 2016, quoted in PMC5915302 Table 1: V-secondary); INTERBIO-21st (Ohuma, Lancet Haematol 2023;10:e756, abstract read on PubMed: preterm risk doubled from 165 g/L) |
| Diastolic low side unchecked: 115/25 was Low | **≤ 56 mmHg is Medium** (user's choice, from three options) | England's national maternity early warning score, Gerry et al. BMJ Med 2024;3:e000748, Table 2 (read in full via PMC11097818): ≤56 scores 2 points (red). Softened to Medium on purpose; its 57–61 one-point band is not used. Flag rate in our training data: 10.5% of rows (5% Africa/Asia) |
| 38.0 °C (100.4 °F) exactly was Normal while the label said "Fever" | **≥ 38.0 °C is High** | MEOWS writes ">38"; the national MEWS 2024 already scores ≥37.6 as 2 points, so 38.0 is red in both |
| A custom range could leave a newly checked side NULL | A NULL side takes the platform line (in the net and in `effective_bounds`); on a side with no severe line a custom value may only **narrow** the platform line (diastolic min ≥ 57, Hb max ≤ 16.0) | builder's call |
| Labels contradicted the net: glucose 40 "Normal" (High risk), random glucose 130 "Diabetes" (Low risk), systolic 95 or diastolic 50 "Normal" (Medium), Hb 10.7 at 20 weeks "Mild Anemia" (WHO: normal in T2) | Labels take the net's lines: glucose **Low / Normal / High** by sample timing (user: three words, no "very"); Hb by trimester (WHO 2024 Table 3) plus **High** > 16.0; BP gains **Low** (systolic 90–99 or diastolic < 57). Rule, tested over every accepted value: a label never reads "Normal" when the net raised that vital | the net's own sources |
| The model answered from her age alone (SpO2-only readings: "low" at 0.82 for 27 years, "high" for 40) | `predict()` returns None unless a measured vital (BP, temperature, heart rate, Hb, glucose) is present; the net scores the reading alone | — |
| The model was certain far outside its training data (Hb 25: "low" at 1.000) | `predict()` names inputs outside the v1 training range (`training_ranges` in `metadata.json`, from the training CSV); such an assessment is `flagged_for_review`, listed in `inputs_used.model_out_of_range` | — |
| "Hemoglobin must be between 2 and 25 g/dL" was read as the normal range | The refusal now says "… to be recorded" (API and portal) | — |

**Not changed here, recorded for the model work:** once the band's stress and activity scores are present the
v1 model ignores haemoglobin completely (Hb 4 and Hb 14 both "low" at 1.00), because those scores exist only
in the non-African training rows while Hb drives the African labels. The net catches every Hb below 11.0, so
the final level is right; the model itself needs retraining to fix it. Also left as published names: a label
may be more cautious than the risk (heart rate 50–59 "Bradycardia", 120–139 systolic "Elevated"/"Stage 1",
99–100.3 °F "Low Grade Fever" over a Low risk); only the reassuring direction is forbidden.

Effect on the training data (`momcare_model/data`, all three splits, 10,512 rows, platform lines, glucose
timing unknown), old net against new net: Low 57.0% → 52.4%, Medium 32.2% → 34.4%, High 10.3% → 12.6%; of
the women the data labels Low, 23.3% → 31.5% are now flagged Medium or High. Most of the rise is the
diastolic line (the American rows alone have 42% of diastolic values ≤56), partly through the "two Mediums
make High" rule. Watch the alert volume; the obstetrician review should look at this line first. None of
this has been reviewed by an obstetrician.

