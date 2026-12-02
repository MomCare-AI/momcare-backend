# Phase 14: Nutrition daily logging

**Date:** 2026-12-02 · **Status:** In review · **Branch:** `feat/phase-14-nutrition` (stacked on Phases 0–13)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 14" (proposal P3, MC-020). Plan: this document.

## Goal

A mother can tell the app what she ate each day — by searching a food table, typing it, or photographing the meal and
confirming what it was — and see a daily **Nutrition Score** against sourced requirements for pregnancy, adjusted for
the conditions her clinicians recorded. Her care team reads the log and the score, and the weekly AI nutrition plan
hears what the log shows.

**Not reviewed by an obstetrician or a dietitian.** Every requirement is cited (below), but the choice of nutrients,
the weights and the condition rules are product decisions awaiting clinical review before real use.

## What was built

App `momcare_platform/modules/pregnancy/nutrition` (label `nutrition`).

| File | What it is |
|---|---|
| `models.py` | `MealEntry` (one food she ate), `MealPhoto` (one photo and its confirm step) |
| `food_table.py` | 59 foods common in Pakistan, **generated** from USDA SR28 by `scripts/build_food_table.py` |
| `foods.py` | Food search behind one interface: `LocalFoodProvider`, `FatSecretProvider`, `search()` |
| `recognition.py` | Meal-photo engine interface: `NoGuessEngine` (default), `FakeMealEngine` (tests/dev) |
| `requirements.py` | The sourced daily requirements (`SOURCES`, `requirements_for`, `reference_payload`) |
| `conditions.py` | Anaemia / hypertension / diabetes from clinician-recorded data, with evidence |
| `scoring.py` | The Nutrition Score, pure arithmetic |
| `services.py` | Entries (today/yesterday rule), photos (confirm/discard), `day_score`, `week_summary` |
| `api/` | Her endpoints, staff endpoints, the requirements reference |

### Data model

- **`MealEntry`**: `organization` (copied from her patient — RLS path and scoping lookup), `patient`, `pregnancy`,
  `log_date` (her local calendar day), `meal_slot` (breakfast/lunch/dinner/snack), `source` (search/typed/photo),
  `provider` (local/fatsecret/none), `food_ref`, `serving_ref`, `food_name`, `serving_description`, `serving_grams`,
  `servings`, `note`, eight nutrient columns (`energy_kcal`, `protein_g`, `carbohydrate_g`, `fat_g`, `fibre_g`,
  `calcium_mg`, `iron_mg`, `sodium_mg`; **NULL = unknown, never 0**), `photo`, `logged_by`, `is_deleted`/`deleted_at`
  (soft delete: the row stays).
- **`MealPhoto`**: `organization`, `patient`, `pregnancy`, `asset` (`MediaAsset(category=meal_photo)`), `status`
  (awaiting_confirmation/confirmed/discarded), `engine`, `suggestions`, `meal_slot`, `log_date`, `photo_kept`,
  `decided_at`, `uploaded_by`.
- `MediaAsset.CATEGORY_MEAL_PHOTO` added (`media.0007`); staff cannot upload that category through the documents API.
- RLS: `nutrition.0002` — ENABLE + FORCE + `tenant_isolation` on `organization_id` (scalar-subquery form, Phase 13),
  fail closed; both tables in `scripts/verify_rls.py`.

### Endpoints

Hers (patient app; `HerView`, every query scoped to her hospital **and** `patient__user`):

| Method | Path | |
|---|---|---|
| GET | `/api/my-nutrition/foods/?q=` | search (`provider`, `fallback_reason`, `source`, `results`) |
| GET | `/api/my-nutrition/foods/{provider}/{food_id}/` | one food's servings |
| GET, POST | `/api/my-nutrition/entries/` | a day's entries (`?date=`, default her today); log a food |
| GET, PATCH, DELETE | `/api/my-nutrition/entries/{id}/` | writes only for her today or yesterday |
| GET | `/api/my-nutrition/score/?date=` | one day's score |
| GET | `/api/my-nutrition/scores/?from=&to=` | daily scores (default 7 days, ≤ 31) |
| POST | `/api/my-nutrition/photos/` | multipart upload → suggestions (none by default) |
| GET | `/api/my-nutrition/photos/{id}/` | the photo and entries confirmed from it |
| POST | `/api/my-nutrition/photos/{id}/confirm/` | `{meal_slot, date?, items[]}` → entries; photo kept or removed |
| POST | `/api/my-nutrition/photos/{id}/discard/` | bytes removed, nothing logged |
| GET | `/api/my-nutrition/photos/{id}/file-link/` | 5-minute signed link (audited) |

Staff (web; `StaffScopedView`, scoped before lookup; another hospital = 404):
`GET /api/pregnancies/{id}/nutrition-log/?from=&to=` (days with entries and scores, `condition_evidence`) and
`GET /api/pregnancies/{id}/nutrition-score/?date=`. Staff never write her log.

Meta (any signed-in user): `GET /api/meta/nutrition-requirements/` — the whole requirements table and its sources.

### The Nutrition Score

For each scored nutrient: **reach** nutrients earn `min(counted / target, 1)`; the **limit** nutrient (sodium, only
with hypertension) earns `max(0, 1 − (counted − limit) / limit)` when the counted amount is over the limit. With
diabetes, carbohydrate earns 0 when it is above 65 % of the counted energy (4 kcal/g).
`score = round(100 × Σ weight × points / Σ weight)`. Weights are 1, and 2 for the nutrient a condition points at.

**Missing data never reads as a good score.** Every counted amount is a lower bound: a typed food or an empty nutrient
adds nothing, so a reach nutrient can only look worse than the truth, and a limit can only be proven exceeded. The
"under the sodium limit" case is therefore *not measurable* and left out of the score (home salt is in no food
table), never counted as full points. A day with nothing logged has `score: null`, `status: "not_logged"`. Every
component is returned (`counted`, `target`, `points`, `status`, `in_score`, `lower_bound`, `sources`, `why`) so the
number can be redone by hand.

### Daily requirements and their sources

| Nutrient | Target | Source (table) |
|---|---|---|
| Protein | ≥ 71 g/day | IOM DRI Macronutrients (2002/2005), summary table "RDAs and AIs, Total Water and Macronutrients", Pregnancy rows; ADA Standards of Care in Diabetes—2025, §15 (nutrition: "minimum of 175 g carbohydrate, 71 g protein, 28 g fiber") |
| Carbohydrate | ≥ 175 g/day | same two sources |
| Fibre | ≥ 28 g/day | same two sources (AI) |
| Iron | ≥ 27 mg/day | IOM DRI (2001), summary table "RDAs and AIs, Elements", Pregnancy rows |
| Calcium | ≥ 1000 mg/day (19–50 y), ≥ 1300 mg/day (14–18 y) | IOM DRI Calcium and Vitamin D (2011), same Elements table |
| Sodium (hypertension only) | ≤ 2300 mg/day | NASEM DRI Sodium and Potassium (2019), summary table, CDRR for pregnancy 14–50 y |
| Carbohydrate share (diabetes only) | ≤ 65 % of energy | IOM DRI Macronutrients, AMDR table (45–65 %, adults) |
| Anaemia line | Hb < 11.0 g/dL (T1/T3), < 10.5 (T2) | WHO 2024 haemoglobin cutoffs, Table 3 — imported from `momcare_model.safety_net`, never retyped |
| Hypertension line | ≥ 140/90 mmHg | ACOG PB 222 — the safety net's `normal_max`, imported |

Also recorded: NICE NG133 (2019) §1.1 advises **against** salt restriction solely to prevent gestational hypertension
or pre-eclampsia — why the sodium line is the general CDRR, not a stricter restriction, and a point for the clinical
review.

**Not scored, on purpose:** energy (the pregnancy EER is +0 / +340 / +452 kcal by trimester on top of an individual EER
that needs her weight, height and activity, which the platform does not hold; calorie targets are also never shown to
her — the care plan's rule); iron/folic-acid supplements (WHO's 30–60 mg daily iron is medication, decided by her
clinician). The cited pregnancy DRIs for the scored nutrients are a single pregnancy value (no trimester split), so the
gestational week enters through the trimester-dependent anaemia line and the returned `gestational_age`/`trimester`;
age enters through calcium.

### Conditions (clinician data only — she never sets them)

`conditions.py`, each with its evidence (`condition_evidence` for staff; names only for her):

- **anaemia**: her latest measured haemoglobin this pregnancy (manual, band or verified lab report; carried forward
  until the next test) below the WHO line for her trimester.
- **hypertension**: `Pregnancy.chronic_hypertension == "yes"`, or her latest blood pressure ≥ 140/90.
- **diabetes**: `Pregnancy.diabetes == "yes"` only.

### Food search

`foods.get_provider()` → **FatSecret** when `DJANGO_FATSECRET_CLIENT_ID` and `DJANGO_FATSECRET_CLIENT_SECRET` are both
set (OAuth 2.0 client credentials, scope `basic`, `foods.search` and `food.get.v4` on `platform.fatsecret.com/rest/
server.api`; the token is cached until a minute before it expires and dropped on an invalid-token error), else the
**local table**. Any FatSecret failure falls back to the local table; the response always says which provider answered
(`provider`) and why (`fallback_reason`: `no_api_key` | `provider_unavailable`). The key and token are never logged
(errors log the exception *type* only) and never returned (tested). When she logs a food, the server looks it up again
through the provider the entry names and multiplies by her portion; nutrient numbers in the request are ignored
(tested by sending `iron_mg: 999`).

**Local table source:** USDA National Nutrient Database for Standard Reference, **Release 28** (USDA ARS Nutrient Data
Laboratory, September 2015, revised May 2016), abbreviated file `ABBREV.txt`. The copy used is the file shipped in the
npm package `fda-nutrient-database@1.0.2` (MIT); the USDA sites were not reachable from the build machine, so
diffing it against the USDA download is a review item. Spot-checked against published SR28 values: lentils #16070 = 116 kcal, 9.02 g protein, 20.13 g carbohydrate, 3.33 mg iron per 100 g. Values are
per 100 g; servings are SR28's own household weights (GmWt_1/2) plus "100 g". The display names and local search
words (roti, dal, palak, …) are ours; every number is USDA's, copied by `scripts/build_food_table.py`, never typed.

### Meal photo — "We think this is…, is this correct?"

Upload = Phase 6 checks (`store_upload`: type sniffed from the bytes, size limits, EXIF stripped), stored as an
**unattached** `MediaAsset(category=meal_photo, purpose=prefill)` that `cleanup_media` removes after 24 h if she never
answers. The recognition engine runs on the stored bytes. **No real food-recognition model exists here**, so the
default engine (`none`) returns no guess and the app says "We could not recognise this meal. Tell us what you ate."
A real engine plugs into `recognition.get_engine()`; `fake` (tests/dev) is labelled `engine: "fake"`. Nothing is
logged until she confirms (`confirm` with the foods she actually ate — suggested or not). On confirm the photo is
kept on her record (`attach`) **only with her `document_storage` consent**; otherwise its bytes are removed at once
(the D22 pre-fill rule). `discard` removes the bytes and logs nothing. Links: 5-minute signed, audited. Staff see a
kept photo through the existing documents endpoints (it is her record's document).

### Feeding the weekly care plan

`care_plans.services.generate_week_plan` → `food_log_summary(pregnancy)` → `nutrition.services.week_summary` over
the **last 7 complete days** (ending yesterday): days logged, average score, how many logged days each scored nutrient
was off target, entries without nutrient data. `summary_lines()` turns it into a fenced "WHAT HER FOOD LOG SHOWS"
block in the **nutrition** prompt only — counts and averages, never a food name, note or photo (tested: the food
names, her note and her first name are absent from the prompt). The summary is stored in the nutrition version's
`inputs["food_log"]`. A failing summary never fails the plan (logged, generated without it). No log = "no
information: do not assume she eats well or badly".

### Tenancy, transfer, data export

- Her views: `her_rows` (her hospital + `patient__user`): another woman at the same hospital or elsewhere = 404.
  Staff views: `scoped_pregnancy` + `scope_to_organization` before lookup; another hospital = 404; her app on staff
  endpoints = 403 and staff on hers = 403.
- Phase 11: `MealEntry` and `MealPhoto` are in `transfers.services._DENORMALISED` (moved by `patient` at acceptance;
  the photo's `MediaAsset` already moves with her documents). The completeness test passes.
- Phase 13: her `my-data-export` has a `food_log` section (her non-removed entries, as the app shows them).

## Builder's calls

1. **Enrolment required to log (D18)**, like symptoms: `organization` is never NULL; no pre-enrolment rows to move.
   Food search alone needs no enrolment (it reads no data).
2. **Today or yesterday only** for create/update/delete (her location's calendar day), the dose-confirmation rule.
3. **Server-side nutrient lookup and snapshot**: the entry stores the numbers at log time (a later food-table change
   does not rewrite her history); the app never sends numbers.
4. **Unknown is NULL**, and every counted amount is a lower bound — the scoring rule that makes "missing data never
   reads as good" hold by construction.
5. **Sodium scored only when proven over the limit** (left out otherwise), only with hypertension; general CDRR
   2300 mg, not a stricter limit (NICE NG133 tension recorded).
6. **Energy not scored**; no calorie numbers shown as targets.
7. **Diabetes from the clinical field only**; one high glucose is not a diagnosis. Hypertension also from the latest
   BP (gestational hypertension is not a field). Anaemia from Hb (a lab value is the WHO definition).
8. **Weights 1 / 2** for a condition's nutrient — a product decision, stated in the payload.
9. **Local table = 59 USDA SR28 foods** chosen for a Pakistani diet (breads, rice, dals, dairy, meat/fish/liver,
   vegetables, fruit, nuts, ghee/oil, sugar). SR28 rather than a South Asian table because a machine-readable,
   citable original file was obtainable; the Pakistan Food Composition Table (2001) was not available in machine
   form. Cooked SR28 foods are mostly "without salt" — the sodium caveat above.
10. **Ghee mapped to SR28 "Butter oil, anhydrous"** (#01003) — the same product (clarified butter fat); named as such.
11. **FatSecret `food.get.v4` iron/calcium read as milligrams** (v2+ documents mg). Not verified against a live key
    (none exists); if a live response shows percentages, `_FATSECRET_FIELDS` must convert them.
12. **No recognition guess by default**; the confirm flow, engine interface and fake engine are built, a real model
    is not.
13. **Meal photo needs no consent to upload** (unattached, 24 h, like the ID pre-fill) but is kept only with
    `document_storage` consent; no new consent purpose (would need frontend consent text).
14. **Score computed on read, never stored** (derived value); the staff log computes each day from one entries query.
15. **Her score shows condition names only**; the evidence (values, dates) is staff-only.
16. **Read-only Django admin** for both tables (her log is her own account).

## Deferred / not built in this phase

- **Real meal-photo recognition** — no model; needs a validated engine (and a decision on sending meal photos to a
  third party). The interface is ready.
- **Voice check-in** — the roadmap says "voice later".
- **FatSecret against a live key** — mocked HTTP only; unverified: response shapes for `food.get.v4`, units, IP
  allow-listing on Railway, and FatSecret's terms on storing its nutrient data (entries keep a snapshot).
- **Barcode search, recipes/mixed dishes** (biryani, haleem) — need a South Asian composite-dish table with sources.
- **A care activity** ("not logging food", "low score") on the worklist — clinical value unclear; not added.
- **Portion photos / gram estimation**, Urdu food names in the table.
- **Clinical review** of the requirement choices, weights and condition rules.

## Verification

Fault injections (protection removed → its test failed → restored → passes):

| Protection | Test that failed |
|---|---|
| her views filter `patient__user` (`her_rows`) | `test_her_log_is_hers_alone` |
| staff view scoped before lookup (`scoped_pregnancy`) | `test_staff_read_her_log_scoped_to_their_hospital` |
| sodium "not measurable" left out of the score | `test_sodium_limit_is_scored_only_when_proven_exceeded` |
| photo kept only with consent | `test_without_consent_the_photo_bytes_go_on_confirm` |
| today/yesterday rule | `test_only_today_or_yesterday_can_be_written` |
| typed food keeps NULL nutrients | `test_a_typed_food_has_unknown_nutrients` |
| default engine never guesses | `test_the_default_engine_never_guesses` |
| food log passed to the nutrition prompt | both tests in `care_plans/tests/test_food_log_feed.py` |

Results (2 Dec 2026):

- `uv run pytest -q -p no:cacheprovider --create-db`: **2818 passed, 5 skipped** (35 new in `nutrition/tests`, 2 in
  `care_plans/tests/test_food_log_feed.py`).
- `ruff check .`: all checks passed; `ruff format` on changed files; `mypy momcare_platform`: no issues (850 files);
  `lint-imports`: 2 kept, 0 broken; `makemigrations --check`: no changes; `spectacular --validate --fail-on-warn`: 0 warnings.
- `scripts/verify_rls.py`: all checks passed, including `nutrition_mealentry` / `nutrition_mealphoto` (unscoped 0,
  hospital A sees only its own 1).
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (runserver as a NOBYPASSRLS role, like production):
  **460 ok**; ERR only the three known AI-without-key 503s. Every new request answered 2xx against the live server:
  `Nutrition Logs` (2), `My Nutrition` (15), both `Meta` → Get Nutrition Requirements.
