# Phase 16: Foundations and the antenatal visit

**Date:** 2026-12-03 · **Status:** In review · **Branch:** `feat/phase-16-foundations` (stacked on the
phases 16–23 design branch)
**Master design:** `2026-12-03-phases-16-23-design.md` §3 (X4, X6, X7, X8, X11), §4, §5 (A2, A3, A6, C6, C2), §6
"Phase 16". Roadmap tracker row 16. Plan: this document.

## Goal

Lay the groundwork the next seven phases build on, without changing anything the live portal or production
depends on, and ship the first clinical feature of the expansion:

1. per-hospital **feature switches** (absent = on, safety features locked);
2. **role plumbing** for the two app-only roles (no feature uses them yet);
3. **metering**: sign-in events and AI usage recorded from now on, so the Phase 23 dashboards start with history;
4. shared **sync** and **PDF** helpers;
5. **obstetric history and risk flags** (display only);
6. the **structured antenatal visit** with **IOM 2009 weight gain**, its vitals through the one reading path.

All six were built; the cut line (item 4) was not needed.

## What was built

### 1. Feature switches (A2/X6)
- `core/organization/features.py`: the catalogue (the only list of keys) — `key`, `label`, `description`,
  `depends_on`, `locked`, `app_key`. **Locked** (listed, never switchable): `sign_in`, `patients`, `readings`,
  `risk_scoring`, `alerts`, `symptom_reports`, `emergencies`, `emergency_contacts`, `consents`, `data_rights`,
  `notifications`. **Switchable**: `nutrition`, `meal_photo_ai` (depends on `nutrition`), `lab_documents`
  (`app_key` documents), `ai_summary`, `ai_care_plans`, `appointments`, `population_insight`, `report_exports`,
  `ngo_band_applications` (`app_key` ngo_band_application), `antenatal_visits` (new).
- `ModuleRegistry` repurposed: **no row = on**, `is_active=False` = off; + `reason`, `changed_by`, `changed_at`;
  `save()` clears the per-hospital cache. Its missing RLS policy added (`organization.0043`, gap 3 of §1.2).
- Reads: `features.is_enabled / features_for / disabled_keys`, cached for `ORG_STATUS_CACHE_SECONDS`, read under the
  bypass with an explicit hospital filter (works from requests, tasks and sweeps alike). A locked key reads on even
  if a row says off.
- Enforcement (`core/common/gating.py`): `FeatureGatedView` (`feature_key`) on every view of a switchable feature;
  `feature_enabled()` / `require_feature()` in background paths. Refusal **403**
  `{detail, code: "feature_disabled", feature}` (`ModuleInactive` was 503 and unused; kept as an alias).
- Gated views: her `my-nutrition/*` (+ `foods/`), staff `nutrition-log|score` → `nutrition`; meal-photo views →
  `meal_photo_ai`; lab review views and her `my-documents`/`my-lab-results` → `lab_documents`; `ai-summary` →
  `ai_summary`; slots, appointments, her `my-appointments` → `appointments`; population insight; report exports;
  hospital and her band applications; the visit views → `antenatal_visits`.
- Gated background work: the AI summary (`generate_patient_summary` makes no call), the weekly care plan and reading
  advice (`ai_care_plans` off → each section's safe generic baseline and the fallback advice, **no AI call**; a
  retry writes nothing, so the sweep does not pile up copies; medicines and notes keep their plan), the meal photo
  analysis (`not_run`), appointment reminders (left unclaimed, so switching back on resumes), the population
  insight (plain statistics paragraph).
- Console: `GET /api/platform-admin/features/`, `GET /api/platform-admin/hospitals/{id}/features/`,
  `PUT …/features/{key}/` (`enabled`, `reason`; audited `hospital.feature_enabled|disabled`). Hospital:
  `GET /api/organization/me/features/` (every staff role). Her app: `features` on `/api/auth/me/` (enrolled) and
  `/api/my-home/` (whose appointments / lab-review pieces are left out when their feature is off).

### 2. Role plumbing (X4)
- `users.0012` seeds `ngo_field_worker` and `family_member`; `ROLE_NGO_FIELD_WORKER`, `ROLE_FAMILY_MEMBER`.
- `core/users/portals.py`: `PORTAL_BY_ROLE` lists every role (`ngo_field_app`, `family_app` for the new ones);
  `portal_for` raises `UnknownRole` for anything unmapped (or no role). Login (before any token), MFA verify,
  verify-email (`_signed_in_response`) and `/auth/me` answer **403 `role_not_supported`**.
- `NGO_TENANT_ROLE_CODES` (portal roles + field worker) and `IsNgoFieldStaff`; `NGO_ROLE_CODES` / `IsNgoMember`
  unchanged, so no NGO portal endpoint opens to a field worker.
- `core/common/links.py::opens_app(user)` (patient, family_member, ngo_field_worker) used by the reset email; the
  NGO web reset page is chosen by `NGO_TENANT_ROLE_CODES`.

### 3. Metering (X11)
- **`AuthEvent`** (`users.0011`; platform-only RLS; UPDATE refused by `momcare_refuse_change()`; DELETE allowed for
  the prune): `kind`, `user`, `email_hash` (HMAC-SHA256 of the lowercased address with `SECRET_KEY`), `role`,
  `portal`, `client_type`, `ip_prefix` (IPv4 /24, IPv6 /48 of the address DRF trusts after `NUM_PROXIES`), `reason`
  (a short code), `created_at`. Written by `core/users/auth_events.py::record` (best-effort, savepoint, bypass)
  from: login succeeded / failed (invalid credentials, inactive, unverified email, tenant access, unsupported role) /
  locked out (login and MFA), MFA code refused, refresh replay (both detection paths), session revoked (logout, one
  device, everywhere, platform admin), password reset requested, password changed (change and reset link).
  `prune_auth_events` (command + beat `users.prune_auth_events`, daily; `MOMCARE_AUTH_EVENT_RETENTION_DAYS`=90).
- **`AIUsageEvent`** (`ai.0016`; RLS on `organization_id`, NULL only through the bypass): `organization`, `feature`
  (summary, reading_advice, note_enhance, care_plan, care_plan_research, population_insight, meal_photo,
  template_enhance, unattributed), `model`, `ok`, `status_code`, prompt/completion/total tokens, `cost`
  (OpenRouter's reported cost, requested with `usage: {include: true}`; **null when absent, never estimated**),
  `latency_ms`. **No prompt and no output.** `openrouter_client` notes every HTTP attempt (retries are billed);
  call sites wrap their work in `core/ai/usage.py::ai_usage(feature, organization_id)`; rows are written on commit
  under the bypass.

### 4. Helpers (X7, X8)
- `core/common/sync.py`: `read_json_body` (gzip, 1 MB after decompression, NaN refused — the band upload's reader,
  moved here and now shared), `read_batch` (1–100 items, UUID `client_id`, unique in the batch),
  `check_client_time` (−30 days … +5 minutes, zone required), `is_stale` (`base_updated_at`), `find_or_create`
  (replay and lost-race → the stored row), `apply_batch` (per-item savepoint; `created | duplicate | rejected |
  conflict`; a bug is not filed as "rejected"), `results_payload`. No feature uses it yet.
- `core/common/pdf.py`: `render_pdf` moved from `reports/exports.py` (layout unchanged), with embedded DejaVu Sans
  regular/bold (`core/common/fonts/`, licence file beside them). Report exports use it.

### 5. Obstetric history and risk flags (C6)
- `Pregnancy`: tri-state `previous_pph`, `previous_stillbirth`, `chronic_kidney_disease`, `autoimmune_disease`
  (added to `FACTOR_FIELDS`), `previous_birth_date` (`patients.0031`).
- `core/patients/risk_factors.py`: `risk_factors(pregnancy)` = `{present, unanswered, derived, interpregnancy_interval
  {months, days, short, threshold_months}, sources, affects_risk_score: false}`; interval = pregnancy start (LMP, else
  EDD − 280 d) − previous birth, short when < 24 months; unknown without either date (never "no"), unknown for a
  previous birth after the start.
- Shown on every pregnancy payload (so on `GET /api/patients/{id}/` → `current_pregnancy`, pregnancy list/detail);
  `risk_factor_count` on the patient list (no extra query).
- `GET /api/patients/{id}/pregnancies/prefill/`: suggestions from her earlier pregnancies on the record (earlier
  "yes" to a history question or long-term condition, a stillbirth outcome, a delivery before 37 weeks by dates,
  the last end date). Nothing saved.
- Data export: the pregnancy section gains every history field and the weight-gain baseline; the transfer snapshot
  copies them too.

### 6. Antenatal visit and IOM weight gain (C2)
- **`vitals.services.record_manual_reading()`**: the body of `POST /api/pregnancies/{id}/readings/`, moved
  unchanged (the view now calls it; every existing reading test passes untouched).
- New app `modules/pregnancy/visits` (label `visits`): `ClinicalVisit` (`visits.0001–0002`, RLS) — organization
  (copied), patient, pregnancy, location, kind `anc`, `visited_at`, `contact_number` (1–8, default from GA, CHECK),
  appointment, `reading` (no DB constraint, like the calibration check: readings partitioning), weight, fundal
  height, FHR / not heard, movements, presentation (from 36 weeks), oedema, urine protein / glucose dipstick,
  `checklist` (refused non-empty until Phase 17's code table), notes, `recorded_by` (prefetched), `updated_by`.
- `services.record_visit`: active pregnancy only; not before the pregnancy began; a booked appointment of hers is
  completed through `appointments.services.complete` (a completed one only linked); the vitals — validated by the
  reading endpoint's own `VitalReadingCreateSerializer` — become one reading through `record_manual_reading`
  (source manual, `recorded_at` = visit time) **in the same transaction**; the visit response embeds the reading
  and its risk block (`risk_changed`, `risk_level`, `level_changed`, `final_source`, `safety_net_level`).
- `update_visit`: clinicians, 24 hours, the visit's own fields only (never vitals, time, appointment) → 409
  `visit_locked` after.
- `flags.py` (display, never alerts): FHR outside 110–160; urine protein ≥ 1+ with the visit's BP ≥ 140/90; FHR not
  heard.
- `weight_gain.py` (IOM 2009 Table S-1) and `Pregnancy.height_cm`, `pre_pregnancy_weight_kg`,
  `pre_pregnancy_weight_source` (BMI derived, `core/common/obstetrics.py::body_mass_index`).
- Endpoints: `GET|POST /api/pregnancies/{id}/visits/` (`?kind=`), `GET|PATCH /api/visits/{id}/`,
  `GET /api/pregnancies/{id}/weight-gain/`, her `GET /api/my-visits/` (date, place, weight, BP; never notes).
- Transfer: `("visits", "ClinicalVisit", "pregnancy")` in `_DENORMALISED` (moved); the sender's snapshot gains
  `clinical_visits` summaries. Her data export gains `antenatal_visits` (as the app shows them).
- Plausibility limits `BODY_MEASURE_LIMITS` (weight 30–200 kg, height 100–220 cm, fundal height 5–50 cm, FHR 50–220
  bpm) served by `GET /api/meta/validation-rules/` (`body_measures`).

## Data model

| Table | Change | RLS |
|---|---|---|
| `organization_moduleregistry` | + `reason`, `changed_by`, `changed_at`; semantics reversed (no row = on) | **new**: `organization_id` |
| `users_authevent` | new | platform-only (bypass), UPDATE refused |
| `users_role` | + `ngo_field_worker`, `family_member` | — |
| `ai_aiusageevent` | new | `organization_id` (NULL via bypass) |
| `patients_pregnancy` | + 4 tri-state history, `previous_birth_date`, `height_cm`, `pre_pregnancy_weight_kg`, `pre_pregnancy_weight_source` | existing |
| `visits_clinicalvisit` | new | `organization_id`; moved on transfer |

## Endpoints

| Method | Path | Who |
|---|---|---|
| GET | `/api/platform-admin/features/` | platform admin |
| GET | `/api/platform-admin/hospitals/{id}/features/` | platform admin |
| PUT | `/api/platform-admin/hospitals/{id}/features/{key}/` | platform admin (audited) |
| GET | `/api/organization/me/features/` | hospital staff |
| GET | `/api/patients/{id}/pregnancies/prefill/` | hospital staff |
| GET, POST | `/api/pregnancies/{id}/visits/` | read: staff; write: clinicians |
| GET, PATCH | `/api/visits/{id}/` | read: staff; correct: clinicians, 24 h |
| GET | `/api/pregnancies/{id}/weight-gain/` | hospital staff |
| GET | `/api/my-visits/` | her (enrolled) |
| (changed) | pregnancy create/update/read, patient list, her `/auth/me`, `/my-home`, login (403 `role_not_supported`) | — |

Postman: web `Platform Admin — Feature Switches` (4), `Organization → Get My Features`, `Patients` (Open New
Pregnancy / Update Pregnancy bodies and descriptions, Get Pregnancy Prefill), `Pregnancy Visits` (5), Auth
descriptions; mobile `My Visits → List My Visits`, Auth/Home descriptions. `chain_ids.py` saves `visit_id`; the
runner runs the console folder as the platform admin and `Pregnancy Visits` as the provider. `seed_api_check` adds
the main mother's height and pre-pregnancy weight, a visit with a BP (`visit_id`), and appointments switched off at
the Phase 9 "staying" hospital (`feature_hospital_id`).

## Builder's calls

1. **Staff `/auth/me` keeps exactly its keys; the staff features map lives on `GET /api/organization/me/features/`
   (open to every hospital staff role).** The design put `features` on `/auth/me` for hospital users, but the
   existing contract test `test_me.py::test_staff_and_admin_responses_are_exactly_what_they_were` pins the live
   portal's staff response key for key ("must not change by even a key"). Her app's `/auth/me` and `/my-home` carry
   the map as designed.
2. **AI usage is attributed by an `ai_usage(feature, organization)` block, not a required `usage=` keyword on the
   client.** `generate_with_retries` serves six features and nests (the summary's shortening pass), the care plan
   sends its sections from worker threads, and existing tests fake the client with the old signature. A context
   value follows all of that; the care plan binds it into its threads (`bind_context`). A call outside any block
   is recorded as `unattributed` (logged), never dropped; a test drives each path.
3. **Each HTTP attempt is one usage row** (retries and the shortening pass included): each one is billed.
4. **Web-search care-plan calls are `care_plan_research`, the plain fallback call `care_plan`.**
5. **Requests now carry `usage: {include: true}`.** The Phase 14 meal-photo privacy test pinned the request body's
   keys; it was updated to allow this one fixed, non-identifying flag (the image and prompt assertions unchanged).
   OpenRouter's docs could not be re-opened from the build sandbox (no network to openrouter.ai): the cost field
   is parsed when present and null otherwise; DEPLOY.md asks for one live check.
6. **Feature reads run under the bypass with an explicit hospital filter**, so tasks and sweeps (no tenant) see the
   same switches as requests. Cached per hospital like the status check; a locked key always reads on.
7. **`ai_care_plans` off keeps the plan** (the safe generic baseline, fallback advice) instead of hiding it:
   prescriptions (`CarePlanMedication`) and notes live on the plan, and switching an AI feature off must not hide
   a medicine.
8. **`meal_photo_ai` gates every meal-photo endpoint** (typed food logging stays under `nutrition`). Separately,
   a feature's global `app_key` (the env-driven app switch) decides only what her app's `features` map shows,
   never server-side access: the env app switches were never enforced server-side and stay so, so a live hospital
   endpoint cannot be closed by an environment variable meant for the app's rollout.
9. **Her home leaves out a switched-off feature's piece** (appointments, pending lab reviews) rather than showing
   data whose endpoint answers 403.
10. **Appointment reminders of a switched-off hospital stay unclaimed**, so switching back on still reminds for
    upcoming ones.
11. **Switching off needs a reason (shown to the hospital); switching on does not.** A row switched back on is kept
    (`is_active=True`); the audit log is the history.
12. **Unknown role → 403 `role_not_supported`, an account with no role too**; a superuser without a hospital keeps
    the Phase 10A "platform" rule.
13. **AuthEvent stores the account id for a wrong password on a real account** (looked up after the failure,
    under the bypass), so "accounts most targeted" works; the answer to the caller is unchanged.
14. **`email_hash` is an HMAC with `SECRET_KEY`**, not a plain hash (a plain SHA-256 of an address is reversible
    with a list of addresses); rotating the key breaks continuity (DEPLOY.md).
15. **AuthEvent is append-only for UPDATE only**: DELETE stays open for the 90-day prune.
16. **The interpregnancy interval uses completed calendar months** and the pregnancy start by dates (LMP, else
    EDD − 280 d); a previous birth after the start is unknown, not negative.
17. **Prefill evidence before Phase 18's birth record**: earlier answers, a stillbirth status, a delivery before 37
    weeks computed from EDD and outcome date, the last outcome date. `multiple_pregnancy` is never carried over.
18. **The new history fields extend `FACTOR_FIELDS`** as the design says, so they also appear in the care plan's
    "conditions" list (labels added) — never in the risk engine (tested: identical assessments with and without).
19. **Default WHO contact number**: the first contact whose target week (12, 20, 26, 30, 34, 36, 38, 40) the visit's
    completed weeks have not passed. Labelled ours; Phase 17's schedule owns windows.
20. **Clinicians write visits, the hospital admin reads** (the `IsClinician` line used for alerts and calibration).
21. **A visit cannot predate the pregnancy and cannot be in the future** (the reading's 5-minute skew rule).
22. **The checklist is refused until Phase 17** defines its WHO-sourced codes; storing unchecked keys would make a
    clinical record of nothing.
23. **Presentation from 36 weeks** (design text) — `unknown` is accepted at any week.
24. **Visit vitals = BP, heart rate, temperature, SpO2, breathing rate, Hb, glucose** (+ glucose context); not age or
    the band's 0–10 scores. Validated by the reading serializer itself.
25. **Plausibility limits** (not alarm lines): weight 30–200 kg, height 100–220 cm, fundal height 5–50 cm, FHR
    50–220 bpm. Weight and height stored to one decimal.
26. **The pre-pregnancy weight needs its source** (measured / self-reported / booking proxy); BMI uses the WHO
    cut-offs IOM uses; the WHO 2004 Asian action points are not applied (§9).
27. **Weight-gain band**: a straight line from 0 at conception to 0.5–2 kg at 13+0 weeks, then IOM's weekly rate
    range (min to max), one decimal; twins have no weekly band (points `unknown`), underweight twins no range.
28. **Visit display flags**: FHR outside 110–160; dipstick protein 1+ or more (trace is not positive) with the
    visit's BP ≥ 140/90; FHR not heard. No fundal-height flag.
29. **The visit's place after a transfer** is the sender's branch, which the receiver cannot read: location is
    prefetched and read through `related_or_none` (the Phase 11 rule), so the visit stays visible with no place name.
30. **Her visit list omits "next contact"**: the schedule is Phase 17's (C1); a field that is always null would be
    a fake.
31. **`render_pdf` moved, not copied**; DejaVu Sans (Bitstream Vera licence, public-domain DejaVu changes) chosen
    over Noto because it was available locally with its licence text and covers Latin Extended-A/B.
32. **The band upload's body reader moved into `sync.read_json_body`** unchanged (the Phase 5 tests cover it), so the
    offline batches and band windows share one gzip/size implementation.

## Deferred / not built in this phase

- **Field-worker and family-member features** (invites with app links, the field app, family grants): Phases 21
  and 19. Only the roles, portals, permission class and link helper exist.
- **Next WHO contact on her visit list, the contact checklist, ANC schedule**: Phase 17 (C1).
- **The AI cost and security dashboards** (data only now): Phase 23. The admin IP allow-list's `ip_refused` event.
- **Confirming OpenRouter's cost field live** (sandbox had no network to openrouter.ai): one check on Railway.
- **Urdu (Arabic-script) shaping in PDFs**: Phase 18 spike.
- **Postnatal (`pnc`) visits**: Phase 18.
- **INTERGROWTH-21st fundal-height centiles** (an option the design names): not built.
- **WHO 2004 Asian BMI action points**: not applied, pending the obstetric review.
- Web/app UI for the new endpoints (frontend repositories).

## Clinical sources

- **IOM/NRC.** *Weight Gain During Pregnancy: Reexamining the Guidelines.* National Academies Press, 2009, Table S-1
  (singleton totals and 2nd/3rd-trimester rates by BMI; provisional twin totals). Facts used with citation. The
  first-trimester 0.5–2 kg is the report's own assumption; the band shape is ours (labelled).
- **WHO.** *Report of a WHO technical consultation on birth spacing*, Geneva 2005 — at least 24 months from a live
  birth to the next pregnancy (the interval flag).
- **WHO.** *Recommendations on antenatal care for a positive pregnancy experience*, 2016, Ch. 3.E Table 3 (eight
  contacts: ≤12, 20, 26, 30, 34, 36, 38, 40 weeks) — the default contact number; rec. B.2.2 (why there is no
  fundal-height flag).
- **FIGO** consensus guidelines on intrapartum fetal monitoring: cardiotocography (Ayres-de-Campos et al., Int J
  Gynaecol Obstet 2015;131:13-24): baseline 110–160 bpm — the FHR display prompt.
- **WHO** recommendations for prevention and treatment of pre-eclampsia and eclampsia, 2011 (definition), and **NICE
  NG133** (2019) §1.5 (dipstick 1+ or more = positive screen to quantify) — the proteinuria prompt; 140/90 is the
  safety net's existing hypertension line.
- The sources above were taken from the master design's source register and the builder's knowledge; **they could
  not be re-opened from this sandbox (no network)** and are listed for the obstetric review's source check.
- **Not reviewed by an obstetrician:** the interval line, the weight-gain band and categories, the visit flags, the
  default contact numbers and the plausibility limits.

## Fault injection (each protection removed, its test seen failing, restored)

1. `record_visit` creating a second reading → `test_a_visit_bp_makes_exactly_one_reading_and_one_assessment` fails.
2. `FeatureGatedView.initial` without `require_feature` → every `test_switching_a_feature_off_answers_403_*` fails.
3. `set_feature` without the locked check → `test_every_locked_feature_refuses_to_switch_off` fails.
4. `portal_for` falling back to `"hospital"` → `test_an_unmapped_role_fails_closed_at_login_and_me` fails.
5. `note_call` storing the model's answer in `model` → `test_one_call_one_row_with_the_providers_numbers_and_no_text`
   fails; the summary's `ai_usage` block removed → `test_the_patient_summary_is_attributed_to_her_hospital` fails.
6. `auth_events.record` storing the address instead of its hash → `test_a_failed_sign_in_is_recorded_*` fails.
7. `update_visit` without the 24-hour check → `test_a_clinician_corrects_a_visit_within_24_hours_only` fails.
8. `my_visit_payload` returning `notes` → `test_her_visits_show_when_where_weight_and_bp_never_the_notes` fails.
9. `generate_week_plan` without the `ai_care_plans` check →
   `test_ai_care_plans_switched_off_keeps_the_plan_without_an_ai_call` fails.
10. The visit list's tenant scoping removed (unscoped queryset) → `test_another_hospital_gets_404_never_403` fails.

## Verification

- **Tests added: 109** — `core/organization/tests/test_phase16_feature_switches.py` (9: catalogue and locked set,
  semantics, dependencies, cache, console off/on with audit, every locked key refused, reason/unknowns, only the
  platform admin, the console list), `core/users/tests/api/test_phase16_roles_and_auth_events.py` (15: every
  seeded role has one portal, the new portals, unmapped and role-less accounts refused at login and `/auth/me`,
  existing portals unchanged, field worker vs NGO portal permissions, app links, each auth-event path, no address
  stored, /24 and /48 prefixes, append-only trigger, prune), `core/ai/tests/test_phase16_ai_usage.py` (8: one row
  with the provider's numbers and no text, failures and missing cost, no key no row, unattributed, research
  variant, worker threads, the summary attributed to her hospital, rollback undercounts),
  `core/common/tests/test_phase16_sync_and_pdf.py` (10), `core/patients/tests/api/test_phase16_obstetric_history.py`
  (12: flags, unknown interval, the 24-month line, bad input, list count, prefill, the risk engine unchanged),
  `modules/pregnancy/visits/tests/` (55: one reading + one assessment per visit BP, alerting, invalid vitals save
  nothing, permissions, cross-hospital 404, 11 validation cases, appointment completion, the 24-hour window, flags,
  a fixed list query count, her list without notes, enrolment, data export, the IOM chart, twins/missing data,
  care-plan labels; and every switchable key gated at one hospital only, dependencies, her home/me maps, no AI
  call with `ai_summary`/`ai_care_plans` off).
- Existing tests: unchanged but one assertion — the meal-photo request body's key set now includes the fixed
  `usage` flag (builder's call 5). Every reading test passes untouched after the `record_manual_reading` move.
- `uv run pytest -q -p no:cacheprovider` (after `--create-db`): **3072 passed, 5 skipped** (baseline before the
  phase: 2963 passed, 5 skipped).
- `uv run ruff check .`: all checks passed; `ruff format` on the changed files; `uv run mypy momcare_platform`:
  no issues in 915 files; `uv run lint-imports`: 2 contracts kept; `makemigrations --check --dry-run`: no changes;
  `manage.py spectacular --validate --fail-on-warn`: 0 warnings.
- `uv run python scripts/verify_rls.py --fresh`: all checks passed, including the new ones (`visits_clinicalvisit`,
  `organization_moduleregistry`, `ai_aiusageevent` scoped 0 / own 1; the NULL-hospital AI row only through the
  bypass; `users_authevent` platform-only and its UPDATE refused even through the bypass, with UPDATE granted to the
  probe so the trigger, not a missing privilege, refuses it).
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role): **3 errors, the three
  AI-without-key 503s only**. Its first run found a real bug — the care plan's condition labels lacked the new
  history answers (KeyError → 500 on four care-plan requests once a pregnancy had `previous_pph: yes`); fixed and
  covered by a test. The mobile folder `My Visits` was moved before `My Sessions` (whose "revoke all" signs her out);
  the mobile re-run: 0 errors, `List My Visits` 200.
- Against a running server on the API-check database as the restricted role (`exercise16.py` in the build
  scratchpad): her `/auth/me` carries `features`; a visit with BP 126/80 and FHR 168 → 201, `final_source` set,
  flag `fetal_heart_rate_outside_110_160`; weight gain `normal`, points `within`; her list shows only `id, kind,
  visited_at, place, contact_number, weight_kg, blood_pressure`; the platform admin switches `antenatal_visits` off
  → the provider's visit list answers 403 `feature_disabled`, `alerts` refuses with 400 `feature_locked`, back on
  → effective; sign-in events written under the restricted role (13 `login_succeeded`, 64-character hashes).
- Fault injection: the ten protections listed above plus the care-plan label coverage, each seen failing with the
  protection removed and passing restored.
