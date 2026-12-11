# Her water log (11 Dec 2026)

Asked for by the patient app (`docs/api/mobile-app-backend-answers-2026-12-11.md`). Part of the Phase 14 nutrition app,
behind the same hospital switch (`nutrition`).

## What it is

- `HydrationEntry`: one drink she logged. It records the day (her local calendar day), `amount_ml` (10–2000) and the kind of
  `drink`: water, milk, lassi, tea/coffee, juice, soup or other.
- Her today or yesterday only, the same rule as her food log. Mistakes are soft-deleted; the row stays.
- `client_id` makes an offline replay safe, even after the day has closed: the same id twice is the stored drink. If she
  removed it meanwhile, the replay answers it with `removed: true`.
- A day above 10,000 ml is refused as a typing slip (`water_day_too_high`). It is a guard, not a limit.
- **Arithmetic only.** A day's total sits beside a cited reference. Nothing is scored (the Nutrition Score is
  unchanged), nothing raises an alert, and nothing becomes a reading.

## The reference, and where it comes from

| Phase | Drinks per day | Source |
|---|---|---|
| Pregnancy | 2,300 ml | IOM 2005 DRI for Water: pregnancy AI 3.0 L total water, about 2.3 L as beverages |
| After the birth, once her latest postnatal visit with a feeding answer recorded breastfeeding (exclusive or mixed) and a baby was recorded as a live birth | 3,100 ml, worded "If you are breastfeeding" | IOM 2005: lactation AI 3.8 L total, about 3.1 L as beverages |
| After the birth, in every other case (no such visit yet, "not breastfeeding", no live birth on record) | 2,200 ml, `applies_to: women`; never mentions a baby | IOM 2005: women 19-50 y AI 2.7 L total, about 2.2 L as beverages |

The breastfeeding line is **opt-in** on purpose. A baby's death after the birth record locks (72 h) is never written back
to the record, so "a live birth and no 'not breastfeeding'" could still show a bereaved mother a breastfeeding line.

WHO's *Domestic water quantity, service level and health* (2nd ed., 2020) reproduces the same IOM values in its Table 3.
That copy was opened and read; the National Academies' own summary table was opened for the total-water figures. EFSA 2010
(2.3 / 2.7 L) counts **total** water, food included, so it is not comparable with a drinks log and is not used. Neither WHO
nor EFSA publishes a drinks-only figure for pregnancy.

**Every answer says the same thing:** this is a general reference for healthy women, not a personal target. She may need
more in hot weather or when active, and a care team's advice to limit fluids comes first.

**Kidney disease:** when `chronic_kidney_disease` is "yes" on her pregnancy, the number is hidden (`reason: ask_care_team`).
Other reasons to restrict fluids (heart disease, severe pre-eclampsia) are not recorded as fields, so the wording covers
them.

**The reference was not reviewed by an obstetrician or a dietitian.** That review is required before real clinical use,
like every other number in the nutrition app.

## Endpoints

**Hers.** The list, POST and `days/` calls need an enrolled pregnancy (403 `enrolment_required`); a `{id}/` call for a drink
that is not hers answers 404.

- `GET /api/my-nutrition/water/?date=` returns `{date, editable, total_ml, reference, reviewed_by_clinician, drinks[]}`.
- `POST /api/my-nutrition/water/` takes `{amount_ml, drink?, date?, client_id?}`. It answers 201, or 200 with
  `sync_status: "duplicate"` for a replayed `client_id`.
- `GET|PATCH|DELETE /api/my-nutrition/water/{id}/`.
- `GET /api/my-nutrition/water/days/?from=&to=` returns her daily totals, newest first (7 days by default, at most 31).

**Staff:** each day in `GET /api/pregnancies/{id}/nutrition-log/` carries `water: {total_ml, drinks}`, and the log carries
`water_reference`. Every query uses a fixed number of database calls (tested).

**Meta:** `GET /api/meta/nutrition-requirements/` carries a `water` block. The table is `requirements.SOURCES`
(`IOM_WATER`, `WHO_WATER_2020`).

## Tenancy and records

- `organization` is copied from her patient. RLS uses the fail-closed policy (`nutrition.0007`), checked by
  `scripts/verify_rls.py`.
- The rows move on a transfer (`transfers._DENORMALISED`).
- Her data export includes them (`water_log`).
- The admin is read-only and nothing is ever deleted.
