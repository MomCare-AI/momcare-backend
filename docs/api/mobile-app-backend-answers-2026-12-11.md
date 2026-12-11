# Mobile app: answers to the backend questions (11 Dec 2026)

Answers to the Flutter app's eight backend points and six missing features. Every path is relative to the API root:
`https://api.momcare.solutions` live, or `http://<host>:8000` locally. "Her" means a signed-in patient (Bearer token).
Send `X-Client-Type: mobile` on login, verify-email, refresh and logout so the tokens come back in the body.

What changed on the backend today for the app is marked **New**.

## 1. Email OTP

Production already sends real email. It goes through Resend's HTTPS API, not SMTP, because Railway blocks outbound SMTP.
You saw the code only in the server log because a local `.env` uses Django's console email backend.

1. `POST /api/auth/patient/register/` with `{email, password, first_name, last_name, phone?, address_line1, address_line2,
   city, state, postal_code, country | country_code, admin1?, admin2?}`.
   It returns `201 {detail, email, email_status}` and no tokens.
   **New:** `email_status` is `sent`, `queued` or `failed`. On `failed`, offer "Send the code again" (step 4).
2. The email holds a 6-digit code (15 minutes, 5 tries) and the link `momcare://verify-email?email=…&code=…`.
3. `POST /api/auth/patient/verify-email/` with `{email, code}` and `X-Client-Type: mobile` returns `200 {detail, access, refresh, user}`.
   A wrong, expired or used-up code is 400.
4. `POST /api/auth/patient/resend-verification/` with `{email}` always returns 200, and the old code stops working.

Throttles: 10 per minute per IP across register, verify, resend, forgot and reset. A 429 while testing is the throttle.

To get real emails on a local backend, the backend owner sets the Resend variables in your local `.env`. Production
keys never go in the app.

## 2. Urdu in API responses

Not built yet: it needs a translator and a clinician to sign off the Urdu first.

**Already bilingual today:**
- danger signs: `GET /api/meta/danger-signs/?phase=antenatal|postnatal|newborn` (signed in), with `label_en` / `label_ur`;
- tips: `/api/my-tips/`;
- weekly content: `/api/my-weekly-content/`;
- consent texts: `/api/meta/consent-texts/?language=ur`;
- crisis helplines: `/api/meta/crisis-helplines/?language=ur`.

**Do now:** save her language with `PATCH /api/auth/me/ {"language": "ur"}`. The backend will use that stored value, not
`Accept-Language`, so text written later by background jobs (notifications) can be in Urdu too.

**Until the Urdu fields exist,** translate in the app by stable codes, never by the English text:
- an alert's `level` and `status`;
- a notification's `notification_type`;
- an error's `code` (for example `consent_required`, `feature_disabled`, `email_unverified`).

A notification `message` can contain a doctor's own words, so never machine-translate it.

**Planned additions:** `reasons_ur` and `status_text_ur` (my-alerts), `reason_ur`, `contact_message_ur` and `notice_ur` (my-risk and my-home),
`message_ur` (my-notifications). Each is null when there is no reviewed Urdu; show the English then.

**Staying English:** EPDS/PHQ-9 questions, PDFs and alert emails. Medicines and doctors' notes stay as the clinician
wrote them. A machine-translated AI care plan needs a clinical decision first.

## 3. NGO consent (`community_outreach`, `home_location`)

These are NOT granted in the app before registration. The NGO field worker takes the `community_outreach` consent in person
when they register her. Her app sees the record only after she links it:

1. The worker shows a 6-digit code. She enters it: `POST /api/my-community/link/ {"code": "123456"}`. A bad or expired code is 400.
2. `GET /api/my-community/` returns her linked records, each NGO's consents, and `consent_text_versions` (today `2026-12-04`).
3. `PUT /api/my-community/{id}/consent/` with `{"purpose": "home_location" | "community_outreach", "status": "granted" |
   "withdrawn", "text_version": "2026-12-04"}`.

Withdrawing `community_outreach` removes her details from that NGO's records **for good** and unlinks her, so show a
strong confirmation first. Granting `home_location` only allows the NGO to store her home; the worker records the place.

There is no official server text for these two yet. Until the owner approves one, ship the app's text for version
`2026-12-04`.

## 4. CORS and `X-Client-Type` — **New**

Native Android/iOS builds never needed this; CORS is checked only by browsers. A browser on an allowed origin may now send
`X-Client-Type`, `X-App-Version` and `Content-Encoding`, on top of the usual Authorization, Content-Type and Accept.

For Flutter web locally:
1. Run on a fixed port, for example `flutter run -d chrome --web-port 5555`.
2. Ask the backend owner to add `http://localhost:5555` to `DJANGO_CORS_ALLOWED_ORIGINS` and `DJANGO_CSRF_TRUSTED_ORIGINS`
   in the local `.env`.
3. Send `X-Client-Type: mobile`, without `withCredentials`.

The live API allows only the momcare.solutions web portal. A hosted Flutter web build would need the owner's decision,
because the 30-day refresh token would sit in browser storage, and patients have no web portal by design.

## 5. Password reset link

`MOMCARE_MOBILE_APP_LINK_BASE` is not set on production, so the default `momcare://` applies. The email carries:

- `momcare://reset-password?uid=<uid>&token=<token>`, which the app should handle. Also register `verify-email` and
  `family-invite` on the same scheme.
- `https://momcare.solutions/reset-password/<uid>/<token>`, a web fallback that works in any browser.

The flow:
1. `POST /api/auth/forgot-password/ {email}` always returns 200.
2. Optionally, `POST /api/auth/verify-reset-token/ {uid, token}` returns 200 `{valid: true}`, or 400 for an expired link.
3. `POST /api/auth/reset-password/ {uid, token, new_password}` returns 200. A 400 carries `detail` (link) or `new_password` (rules).

A link lives 1 hour and dies once she signs in. The reset signs out every session, so send her to login afterwards.

Some mail apps do not make a `momcare://` link tappable, so she may only be able to tap the web fallback. Switching to
https app links (`https://momcare.solutions/app/…`) is possible later; it needs the app's signing details and two files on
the website.

## 6. Unverified account at login — **New code key**

Login does **not** resend the code; the app does. An unverified patient with the right password gets:

```
403 {"detail": "Confirm your email before signing in.", "code": "email_unverified", "requires_email_verification": true}
```

On that answer:
1. Open the code screen.
2. Call `POST /api/auth/patient/resend-verification/ {email}`. Give its button a 60-second cooldown.
3. Call `POST /api/auth/patient/verify-email/` with `X-Client-Type: mobile`. That signs her in directly.

A wrong password stays `401 Invalid credentials.`, so the unverified state is revealed only to the right password.

## 7. Meal-photo AI consent (`ai_meal_recognition`)

There is no approved wording yet; the server holds only the version id `2026-12-02`. The owner will publish the approved
text through the console. From then on:

- `GET /api/meta/consent-texts/?purpose=ai_meal_recognition&language=ur` (public) returns it as a version with
  `source: "server"`. While the current version says `source: "app"`, show your own bundled text for that version.
- **New:** `GET /api/app/config/` now reports a published version as current too.

Grant or withdraw with `PUT /api/my-consents/ai_meal_recognition/ {"status": "granted" | "withdrawn", "text_version": "<shown>"}`.

When a photo analysis says `consent_required`:
1. Ask her.
2. Record the consent.
3. Retry with `POST /api/my-nutrition/photos/{id}/analyse/`.

## 8. First platform admin and a test hospital (local only)

Never create test hospitals or patients on `https://api.momcare.solutions`: records are never deleted. Point debug
builds at a local backend.

### Setup

1. Install Postgres.
2. In the backend: `uv sync`, then copy `.env.example` to `.env` and set `DATABASE_URL` and `DJANGO_SECRET_KEY`.
3. Add these to `.env`:
   - `DJANGO_EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend`, so codes and invitation links print in the
     runserver window;
   - `DJANGO_MOMCARE_APP_FEATURES_ENABLED=<the app features you are testing, comma-separated>`. Otherwise
     `/api/app/config/` reports them all off.
4. Run `uv run python manage.py migrate`.
5. **Quick path:** run `uv run python manage.py seed_api_check`. Every password is `ApiCheck!2026`, and it creates:
   - a hospital admin `admin@apicheck.test`;
   - staff `provider@`, `nurse@` and `care_manager@apicheck.test`;
   - a platform admin `platform@apicheck.test`;
   - `mother@apicheck.test`, enrolled at 24 weeks.
6. Start the server with `uv run python manage.py runserver 0.0.0.0:8000`.
   - **New:** the Android emulator reaches it at `http://10.0.2.2:8000`, which is now allowed by default.
   - A phone on the same Wi-Fi uses `http://<laptop IP>:8000`. Add that IP to `DJANGO_ALLOWED_HOSTS` in the local `.env`,
     plus a debug-only cleartext exception in Android.

### The full real flow

1. Run `uv run python manage.py createsuperuser`. That account is the platform admin.
2. `POST /api/organization/onboard/` registers the hospital and answers `pending`.
3. As the platform admin, `POST /api/platform-admin/hospitals/{id}/approve/`. You can also do this in the web console.
4. As the hospital admin, `POST /api/staff/` invites staff. Use the printed link's uid and token in
   `POST /api/auth/reset-password/`.
5. App: register, then verify-email.
6. App: `PATCH /api/my-profile/` until `missing_fields` is empty.
7. App: `POST /api/my-requests/ {organization, location?}`.
8. Staff: `POST /api/patients/` with `join_request`. That save enrols her.

## Features the app listed as missing

| Feature | Status |
|---|---|
| Doctor selection | **New:** each slot in `GET /api/my-appointments/available-slots/` carries `staff_id` beside `staff_name`, and `?staff=<staff_id>` shows only that doctor's slots. She chooses the doctor for that appointment; her care team is set by the hospital and is never written from the app. |
| Notification deletion | **New:** `DELETE /api/my-notifications/{id}/` returns 204, or 404 if the notice is not hers. Only the notice goes. The alert itself stays in `/api/my-alerts/`. |
| In-app video calls | Exists, behind the hospital's `teleconsult` switch and the app rollout list. Steps:<br>1. List video slots: `available-slots/?mode=video`.<br>2. Book with `video_terms_acknowledged: true` and `video_terms_version: "2026-12-03"`.<br>3. Join through `GET /api/my-appointments/{id}/join/`, from 15 minutes before the start to 30 minutes after the end.<br>The public meet.jit.si is a demo service; real use needs a hosted Jitsi (owner decision). |
| Privacy switches | Exists. `GET /api/my-consents/` lists the six purposes, and `PUT /api/my-consents/{purpose}/` turns one on or off. Treat `not_recorded` as off. Related: family access `/api/my-family-access/`, data export `POST /api/my-data-export/`, account closure `POST /api/my-account/closure/`. Alerts and emergency notices cannot be muted, by design. |
| Water and supplement tracking | Supplements the doctor prescribed already work: `GET /api/my-medicines/doses/?date=`, and confirm with `POST /api/my-medicines/doses/{id}/confirm/ {"status": "taken" \| "skipped"}`. Supplements she adds herself stay as reminders on the phone. **New:** water, see the section below. |
| Clinic care requests | Please say what the screen is for. Joining a hospital is `POST /api/my-requests/`, a visit is the appointments endpoints, and feeling unwell is `POST /api/my-symptoms/`. There is no free-text message to the clinic, on purpose: nobody watches that channel, and urgent matters go through symptoms and alerts. |

## Water log — **New**

Behind the hospital's `nutrition` switch. Without an enrolled pregnancy, the list, POST and `days/` calls answer 403
`enrolment_required`; a `{id}/` call for a drink that is not hers answers 404 `Drink not found.`

- `POST /api/my-nutrition/water/` with `{"amount_ml": 250, "drink": "water", "date": "YYYY-MM-DD", "client_id": "<uuid>"}`.
  - Only `amount_ml` is required (10–2000). `drink` is one of `water`, `milk`, `lassi`, `tea_coffee`, `juice`, `soup`,
    `other`, and defaults to `water`. `date` defaults to her today; only today and yesterday are accepted.
  - Answers 201 with `sync_status: "created"`. The same `client_id` again answers 200 with `sync_status: "duplicate"` and
    the stored drink, even after its day has closed. Send a `client_id` from the phone so an offline retry never logs a drink twice.
    If she removed that drink meanwhile, the replay answers it with `removed: true`: drop it on the phone.
  - A day above 10,000 ml is refused: 400 `water_day_too_high`.
- `GET /api/my-nutrition/water/?date=` returns `{date, editable, total_ml, reference, reviewed_by_clinician, drinks: [{id, date,
  amount_ml, drink, drink_display, client_id, removed, editable, created_at, updated_at}]}`. POST, PATCH and `GET {id}/`
  return one drink in that shape (POST adds `sync_status`), with no `reference`.
- `PATCH /api/my-nutrition/water/{id}/` takes `{amount_ml?, drink?}`; `DELETE` answers 204. Both work today and yesterday only.
- `GET /api/my-nutrition/water/days/?from=&to=` returns `{from, to, reference, reviewed_by_clinician, days: [{date, total_ml,
  drinks}]}`, newest first (7 days by default, at most 31).

`reference` is `{drinks_ml, applies_to, reason, note, sources}`. Show it as a reference line, not as a goal she failed:
- During pregnancy it is 2300 ml (`applies_to: "pregnancy"`).
- After the birth it is 3100 ml (`applies_to: "breastfeeding"`, `note` starts "If you are breastfeeding.") only once a
  clinician has recorded breastfeeding at a postnatal visit. Otherwise it is the general women's 2200 ml
  (`applies_to: "women"`), which never mentions a baby. Do not add breastfeeding or baby wording of your own around it: some
  mothers will have lost their baby.
- With kidney disease on her record, `drinks_ml` is null and `reason` is `"ask_care_team"`.

Always show `note`. It says this is a general reference, that she may need more in hot weather, and that her care team's
advice to limit fluids comes first. Nothing here is scored or raises an alert.

## Fixes from a review of the app's endpoints — **New**

On 11 Dec we reviewed every `/api/my-*` endpoint the app calls. These changes are live, and they change what the app may
receive:

**Sign-up and joining a hospital**
- `verify-email` accepts the code as a number too (`"code": 12345` for `012345` keeps its leading zero). A field that is not
  text gets a 400, never a 500.
- Registering again with an unverified address after a sign-in attempt used to answer 500. It now replaces the old attempt
  (201), as it always did without the sign-in attempt.
- `POST /api/my-requests/` from a woman a hospital has already enrolled answers 409 `{"code": "already_enrolled"}`. A move to
  another hospital is a transfer that her hospital starts.
- `POST /api/my-requests/{id}/withdraw/` accepts no `note`, a `null` one, or text up to 500 characters (before, `null`
  answered a misleading 409).
- A family invitation to an address whose patient sign-up is not yet verified answers 409 `address_not_available`.

**Offline retries.** Send a `client_id` (UUID made on the phone) so a retry never files twice. A replay answers 200 with the
stored row and `sync_status: "duplicate"`; the first answer is 201 with `sync_status: "created"`.
- `POST /api/my-symptoms/` takes an optional `client_id`. A replay sends nothing to her or the care team again.
- `POST /api/my-nutrition/entries/` takes an optional `client_id`. Each entry now also carries `client_id` and `removed`.
- Confirming a meal photo twice at once now logs it once; the second answers 409 `photo_already_decided`.

**After the birth**
- `GET /api/my-tips/` without `?week=` answers `{week: null, tips: []}` after the birth, like her home.
- `GET /api/my-anc-schedule/` keeps the gestational age at the birth instead of counting on from the due date.
- `GET /api/my-visits/` takes `?kind=anc|pnc`. With the hospital's antenatal visits switched off, `?kind=pnc` still lists her
  postnatal visits (the list without `kind` answers 403 `feature_disabled`, as before).

**Other fixes**
- `GET /api/my-symptoms/{id}/` shows the published danger-sign wording, as the list does.
- Dates in her screening message, her care plan's "this month", and the 24-week rule for baby movements and the 37-week flag
  (`before_37_weeks`) and advice on contraction sessions follow her hospital's day, not the server's UTC day.
- `POST /api/my-appointments/{id}/reschedule/` needs her open pregnancy, like booking (403 `enrolment_required`). Slots of a
  doctor who has been deactivated, or of a closed branch, are no longer listed or bookable (409).
- Impossible dates (`2026-02-30T10:00:00+05:00`) in contraction sessions and band windows answer 400, not 500.
- `GET /api/health-camps/` answers 400 for `latitude=NaN` and similar input, not 500.
- An NGO link code refused as `already_linked` is now spent: asking again with it answers 400.
