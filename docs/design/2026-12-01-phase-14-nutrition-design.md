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

- ~~**Real meal-photo recognition**~~ — built in the addendum below (AI vision model, with its own consent); its
  accuracy is not measured.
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

## Addendum (2 Dec 2026): USDA FoodData Central provider

**Why:** without a FatSecret key, live search only knew the 59 local foods. USDA FoodData Central (FDC) is free,
public domain (CC0 1.0, so storing a snapshot on her entry raises no licence question, unlike FatSecret) and needs only
an api.data.gov key.

**What was built** (`foods.py::UsdaFdcProvider`, provider value `usda_fdc`, migration `0003_usda_fdc_provider` for the
`MealEntry.provider` choice):

- Search: `POST https://api.nal.usda.gov/fdc/v1/foods/search` with `{query, dataType: ["Foundation", "SR Legacy",
  "Survey (FNDDS)"], pageSize: 20}`; results not of those types are dropped by us too (never a branded label).
  Search results carry no servings (like FatSecret): the app calls Get Food.
- Detail: `GET https://api.nal.usda.gov/fdc/v1/food/{fdcId}?format=full`. Nutrients are FDC's per-100 g values, matched
  by FDC nutrient **id** (the legacy SR number is the fallback for the abridged shape) and kept only when the unit is
  the one we store; servings = `100g` plus each `foodPortions` entry with a positive `gramWeight` (`p<portion id>`,
  description from `portionDescription`, else amount + unit + modifier), nutrients scaled by grams.
- Order: FatSecret (if keyed) → USDA FDC (if keyed) → local table. A provider that fails **or finds nothing** hands
  over to the next; the local table always answers, so search never fails because a provider is down.
  `fallback_reason` gains `no_results`.
- Detail/logging through FDC while FDC is down = 503 `food_provider_unavailable` (unchanged contract; the local table
  cannot answer for an FDC id).

**Nutrient mapping** (FDC nutrient table, `nutrient.csv` in the FDC download / the `nutrient` object of the API;
id → legacy SR number):

| Our key | FDC id (SR #), in order of preference | Unit |
|---|---|---|
| `energy_kcal` | 1008 Energy (208); 2047 Energy, Atwater General Factors (957); 2048 Energy, Atwater Specific Factors (958) | kcal |
| `protein_g` | 1003 Protein (203) | g |
| `carbohydrate_g` | 1005 Carbohydrate, by difference (205); 1050 Carbohydrate, by summation (205.2) | g |
| `fat_g` | 1004 Total lipid (fat) (204) | g |
| `fibre_g` | 1079 Fiber, total dietary (291) | g |
| `calcium_mg` | 1087 Calcium, Ca (301) | mg |
| `iron_mg` | 1089 Iron, Fe (303) | mg |
| `sodium_mg` | 1093 Sodium, Na (307) | mg |

Sources: USDA ARS, *FoodData Central API Guide* (fdc.nal.usda.gov/api-guide) and the FDC data dictionary / `nutrient.csv`
(FoodData Central, USDA ARS Beltsville Human Nutrition Research Center). These ids are the same SR28 nutrients the local
table uses (SR #203/204/205/208/291/301/303/307), so an FDC lentil and a local lentil agree (tested on SR #16070 =
FDC 172421: 116 kcal, 3.33 mg iron per 100 g). **Not re-fetched live:** the build sandbox cannot resolve
`api.nal.usda.gov` or `fdc.nal.usda.gov`, so the ids, payload shapes and data-type names are from the published
documentation and were not checked against a live answer. Live verification is pending on Railway (DEPLOY.md gives the
one request to make).

### Builder's calls (addendum)

17. **Enabled only when `DJANGO_USDA_FDC_API_KEY` is set; no `DEMO_KEY` default.** DEMO_KEY is limited per IP to about
    30 requests an hour and 50 a day: in production most searches would be refused, each adding a slow round trip
    before the local table answers. A real key is free and takes a minute (DEPLOY.md). Setting the variable to
    `DEMO_KEY` still works for a quick trial.
18. **Key in the `X-Api-Key` header** (api.data.gov accepts it), never the `api_key` query parameter: httpx and proxies
    log URLs. Errors log the failure kind (`HTTP 429`, `request failed (ConnectTimeout)`) only. Tested: the key is in no
    response, no log line, no URL, no body.
19. **Generic foods only** (Foundation, SR Legacy, Survey (FNDDS)); Branded excluded at the request and again on our
    side, and a branded id on Get Food is 404: label data is per serving, often incomplete, and floods searches.
20. **A value in an unexpected unit is unknown** (`None`), never converted or trusted — e.g. energy in kJ (1062) is
    ignored. Missing stays `None`, never 0 (the scorer's lower-bound rule).
21. **Energy falls back to Atwater 2047 then 2048**: Foundation foods often publish only these; general factors first
    because SR28 (the local table) used general factors for most foods.
22. **An empty external answer moves on** (`fallback_reason: no_results`): FDC does not know "palak" or "roti"; the
    local table's Urdu/Punjabi words do. Applies to FatSecret too.
23. **Caching**: search 6 h (keyed on the normalised words, hashed), food 24 h, in the Django cache (FDC data changes a
    few times a year). A **429 pauses FDC for 5 minutes** (cache flag) so a rate-limited hour does not spend every
    search on a refusal. Timeouts 3 s connect / 5 s total.
24. **One `fallback_reason` for every failure** (`provider_unavailable`), as before: the app's contract stays the same;
    the log says which failure.

### Verification (addendum)

Fault injections (protection removed → its test failed → restored → passes): our own data-type filter on search
results; the 429 cooldown; the unit check; the Branded refusal on Get Food.
Test-ordering note: the log assertion attaches its handler to the module logger and re-enables it, because an earlier
test's `dictConfig` disables existing loggers.

Results (2 Dec 2026):

- `uv run pytest -q -p no:cacheprovider --create-db`: **2900 passed, 5 skipped** (14 new in
  `nutrition/tests/test_usda_fdc.py`, HTTP mocked at `httpx.request` only).
- `ruff check .`: all checks passed; `ruff format` on changed files; `mypy momcare_platform`: no issues (867 files);
  `lint-imports`: 2 kept, 0 broken; `makemigrations --check`: no changes; `spectacular --validate --fail-on-warn`: 0 warnings.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors`: **470 ok**; ERR only the three known AI-without-key 503s
  (no key set, so Search Foods answered from the local table as before).
- Real network, key set: the sandbox proxy refuses `api.nal.usda.gov`; `foods.search("lentils")` answered
  `provider: local`, `fallback_reason: provider_unavailable` in 0.29 s, logging `request failed (ProxyError)` and not
  the key. **A live FDC answer has not been seen yet**: first check on Railway once the key is set (DEPLOY.md).

## Addendum (2 Dec 2026): AI meal-photo recognition with a nutrition total

**Goal (product owner):** she photographs a meal → the app shows what is on the plate with estimated portions and the
**total nutrition** (per item and total: energy, protein, carbohydrate, fat, fibre, iron, calcium, sodium) → she
corrects or confirms → it is logged. Like common calorie-photo apps, with the platform's rules: estimates labelled as
estimates, numbers from food tables, her consent before her photo leaves.

### What was built

- **`recognition.OpenRouterVisionEngine`** (`engine: "ai_vision"`): the stored photo (already type-checked and
  EXIF-stripped by the Phase 6 upload) goes to OpenRouter as a `data:` URL with a fixed JSON-only prompt
  (`VISION_PROMPT`): `{"items": [{name, estimated_grams, confidence}]}`, generic English names, "unknown" allowed,
  at most 8, **no nutrient values**. `openrouter_client.generate_with_image()` sends exactly `model`, `max_tokens`,
  `temperature: 0`, `response_format: json_object` and one message (prompt + image) — no `user` field, no metadata
  (tested by key set and by searching the request for her email, names, ids, MRN, national ID and hospital name).
  `parse_items()` refuses anything that is not that JSON (prose, wrong keys, non-list, only junk items), strips markup
  from names, clamps grams to 5–1500 (whole grams; ≤ 0, booleans and text = unknown) and confidence to 0–1, keeps at
  most 8 items and ignores every other key (calories, nutrients).
- **`photo_analysis.py`**: each recognised name is searched through the **same provider chain** as her food search
  (FatSecret → USDA FDC → local SR28); the first provider whose first result has a gram-weighed serving is the match
  (FatSecret/FDC search results carry no servings, so the food is fetched). Nutrients = that serving × grams, rounded
  exactly as a logged entry (`scaled()` and `servings_for_grams()` are shared with `services._apply_item`), so the
  estimate she sees equals what confirm logs. Item status: `matched`, `not_found` (no table knows it), `unrecognised`
  (the model said "unknown"), `needs_portion` (matched, no usable weight). Totals = the sum of known values; any
  unmatched item or missing nutrient → `incomplete: true` (every total a lower bound, the scorer's rule).
- **Consent `ai_meal_recognition`** (new D22 purpose, `patients.0030`, text version `2026-12-02`): grantable through
  the existing consent endpoints (her `PUT /api/my-consents/ai_meal_recognition/`, staff `POST /api/patients/{id}/consents/`).
  Without it an external engine is never called: `analysis.status: consent_required` (+ `code`, `consent_purpose`);
  checked again on the worker just before the call.
- **Flow**: `POST photos/` stores the photo, then `request_analysis()` → `enqueue()` task `ai.analyse_meal_photo`
  (queue `ai`); without a broker it runs inline and the upload answers `done`/`failed`; with one, `pending` and the
  app polls `GET photos/{id}/`. Any failure (HTTP error, timeout, junk answer, a PDF, an expired photo, an exception)
  → `failed` with a plain message, never a 500, nothing logged. New: `POST photos/{id}/analyse/` (retry from
  `consent_required` or `failed`; 409 `analysis_not_rerunnable` otherwise), `POST photos/{id}/estimate/` (her edited
  list → per-item nutrients and totals; nothing saved). Confirm (and Create My Food Entry) items take `grams` (whole
  grams 1–3000, measured against `serving_id` or the food's 100 g serving; not together with `servings`); typed items
  may carry grams (kept as the portion, nutrients still NULL). Confirm adds `logged_totals`.
- `MealPhoto.analysis_status` + `analysis` (JSON: items, model, analysed_at, failure), `nutrition.0004`; totals are
  computed on read. `photo_body` gains `analysis`; `suggestions` stays (now the matched foods) for the first app build.
- Settings: `DJANGO_MOMCARE_MEAL_RECOGNITION_ENGINE` defaults to `ai_vision` when `DJANGO_OPENROUTER_API_KEY` is set,
  else `none`; `DJANGO_MOMCARE_MEAL_VISION_MODEL` (default `google/gemini-3.8-flash`; the first default, `gemini-2.5-flash`, was retired by OpenRouter -- found by the live check on 2 Dec 2026). Tests force `none` and no key.
  `scripts/api_check/full_local.sh` runs the server with `fake`.

### Builder's calls (addendum 2)

25. **The model names foods and grams; it never supplies a nutrient.** Totals are checkable against USDA/FatSecret
    tables, and a model's arithmetic (or a prompt-injected number) cannot reach her log or her score.
26. **First search result = the match, shown by name.** No hidden fuzzy ranking: she sees "matched to Lentils (masoor
    dal), cooked" and can swap it via food search + estimate. A name no table knows (e.g. "chicken biryani": no
    composite-dish table yet) is shown as `not_found`, never mapped to a part of the name ("chicken").
27. **A new consent purpose**, not `document_storage`: storing a document on her record and sending a photo to a
    third-party AI are different permissions. Never asked = no (D22). The fake engine (never leaves the platform)
    needs no consent.
28. **A dedicated vision-model setting** instead of `AIProviderConfig.current_model`: the platform admin picks that
    model for text summaries and it need not accept images; reusing it could silently break recognition.
29. **Upload stays 201** in both modes (the photo resource exists either way); `analysis.status` says whether to poll.
    Inline, the AI call happens inside the request transaction (`ATOMIC_REQUESTS`), as the OCR inline path does; the
    timeout is 30 s, under gunicorn's 60 s.
30. **Whole grams** in requests: on the 100 g serving a gram is exactly the entry's precision (servings to the cent),
    so estimate and logged entry agree to the cent.
31. **Estimate is stateless** (her edits are not stored on the photo): confirm is the only write, and it looks every
    food up again.
32. **Retry only from `consent_required` or `failed`**; a `done` analysis is not re-sent (cost, and her edits belong
    in estimate).
33. **Grams clamped to 5–1500 g** per item (a plate item outside that is an estimation error, not a portion);
    confidence is shown, never used to drop an item (she decides).

### Deferred / not built (addendum 2)

- **Accuracy is unmeasured**: no labelled photo set of Pakistani meals exists here; neither the model's food names
  nor its gram estimates have been checked against weighed portions. The app must keep the "estimate — check
  portions" wording; not reviewed by a dietitian.
- **Composite dishes** (biryani, haleem, nihari, karahi): the local table has none, so they come back `not_found`
  unless FatSecret/FDC knows the name — needs a sourced South Asian recipe table.
- **Consent wording in the app**: the mobile app must show the `ai_meal_recognition` text (version `2026-12-02`)
  before asking; the backend only records the answer.
- **OpenRouter data handling**: OpenRouter forwards the image to the model provider (Google for Gemini); a data-
  processing review of that path is pending before real patient use.
- Live call never made from the build sandbox (no key); HTTP mocked with a realistic chat-completions answer.

### Verification (addendum 2)

Fault injections (protection removed → its test failed → restored → passes):

| Protection | Test(s) that failed |
|---|---|
| consent gate (`_may_send` → always true) | `test_without_her_ai_consent_the_photo_never_leaves_and_she_can_allow_it_and_retry`, `test_a_consent_withdrawn_while_queued_stops_the_call` |
| nutrients only from the tables (an AI-style number written into an item) | `test_she_sees_the_foods_portions_and_a_total_from_the_food_tables`, `test_numbers_from_the_model_are_clamped_and_names_cleaned` |
| nothing but prompt + image in the request (a `user` field added) | `test_the_ai_request_carries_the_prompt_and_the_image_and_nothing_about_her` |
| `incomplete` when an item is unmatched | the two total tests above and `test_she_corrects_the_list_and_gets_a_fresh_total_then_confirms_it` |

Results (2 Dec 2026):

- `uv run pytest -q -p no:cacheprovider --create-db`: **2920 passed, 5 skipped** (20 new in
  `nutrition/tests/test_meal_recognition.py`, OpenRouter mocked at `httpx.post`, FDC at `httpx.request`).
- `ruff check .`: all checks passed; `ruff format` on changed files; `mypy momcare_platform`: no issues (872 files);
  `lint-imports`: 2 kept, 0 broken; `makemigrations --check`: no changes; `spectacular --validate --fail-on-warn`: 0 warnings.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (NOBYPASSRLS role, engine `fake`): **472 ok**; ERR only
  the three known AI-without-key 503s. Upload / Get / Retry Meal Photo Analysis / Estimate Meal Photo Nutrition /
  Confirm / File Link / Discard and Update My Consent all 2xx against the live server.
