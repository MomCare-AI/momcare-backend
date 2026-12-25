# MomCare Plus, step 1 (26 Dec 2026)

Owner's request: the AI assistant and the meal photo scan cost money to run, so give everyone a small free amount and
let a subscription raise it. Limits agreed with the owner on 26 Dec 2026. **Step 1 takes no payment**: a platform admin
gives Plus. Taking money (Google Play, JazzCash, Easypaisa) is step 2 and needs the owner's merchant account.

## What was decided

| | Free | Plus |
|---|---|---|
| AI assistant questions in 24 hours | 3 (was 10 for everyone) | 30 |
| Meal photo scans in 24 hours | 1 (had no daily limit) | 10 |

1. **Safety is never limited** (design X14 stands). Readings, risk, alerts, SOS, danger-sign reports, appointments, care
   plan, messages, medicines and lab reports never read `billing/plus.py`. A question with a danger sign or self-harm
   words is answered before any limit is looked at, is never counted, and is not held by the 5-a-minute limit: it
   makes no AI call.
2. **Plus is given to a hospital (all its patients) or to one mother.** Either is enough; the one that lasts longest is
   shown. `ends_on` is its last day (UTC date), null = until ended. The grant moves with nobody: a transferred mother has
   her new hospital's plan, and keeps a grant of her own.
3. **What she got nothing from is not counted**: an assistant that could not answer (`unavailable`), a scan that failed
   or found no food, a photo waiting for her consent, a scan the worker lost (still pending after 15 minutes). Typing
   food is never limited. Uploads keep their own limit (60 an hour), which bounds failed scans.
4. **"A day" is a rolling 24 hours**, as before; `resets_at` says when the next one is free.
5. **Getting Plus keeps her count** (3 asked, then Plus = 27 left), so switching back and forth gives nothing extra.
6. **No invented way to pay.** `payments_available` is `payments.provider().takes_payments` (false: no gateway), and the
   app shows "ask your hospital" while it is false.
7. This is separate from a hospital's `Subscription` and invoices: giving Plus bills nobody.

## API

- `GET /api/my-plan/` (her app): `{plan, source, ends_on, today: {assistant, meal_scan}, plans: {free, plus},
  payments_available}`; each of `today` is `{limit, used, left, resets_at}`.
- `GET /api/my-assistant/` keeps its keys (`questions_left_today`, `daily_limit` follow her plan) and adds `plan`,
  `resets_at`.
- `POST /api/my-assistant/ask/`, `POST /api/my-nutrition/photos/`, `POST .../photos/{id}/analyse/`: 429
  `{detail, code: "daily_limit_reached", feature, plan, limit, plus_limit, resets_at}`. A refused photo is not stored.
- Console: `GET|PUT|DELETE /api/platform-admin/hospitals|users/{id}/plus/`, `{ends_on?, note?}`; audited `plus.given`,
  `plus.updated`, `plus.ended`. The note is never shown to her.

## How it is built

- `billing.PlusGrant`: organization XOR user (CHECK), one open grant each (partial unique indexes), platform-only RLS.
  `plus.plus_for(user)` reads it under the bypass with an explicit filter on her and her hospital.
- Questions stay in the throttle history (cache), one history whatever her plan. Scans are counted from `MealPhoto`
  rows, under an advisory lock per account in the transaction that marks the photo as being looked at.
- Settings: `DJANGO_THROTTLE_ASSISTANT` (3/day), `DJANGO_THROTTLE_ASSISTANT_PLUS` (30/day),
  `DJANGO_MOMCARE_MEAL_SCANS_FREE` (1), `DJANGO_MOMCARE_MEAL_SCANS_PLUS` (10).

## Known limits

- Assistant questions are counted in the cache: two sent at the same instant can both pass on the last one, and a
  cleared cache starts the day again.
- The console endpoints have no portal screen yet.
- Meal results are estimates no dietitian has reviewed. Get that review before charging for them.
