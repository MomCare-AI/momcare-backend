# Push notifications (22 Dec 2026)

Owner's request: when her care team replies to her message, her phone should show it even with the app closed.
Until now the reply produced only an in-app notice (`care_message_reply`), which she saw the next time she opened
the app. Phase 7 (decision D12) left push as an unregistered stub in `core/notifications/channels.py`; this builds it.

## What was decided

1. **Firebase Cloud Messaging, HTTP v1**, called directly (`POST https://fcm.googleapis.com/v1/projects/{id}/messages:send`).
   No Firebase Admin SDK: one dependency, `google-auth`, signs the service-account JWT (it brings `cryptography`);
   the token exchange and the sends use `httpx`, already a dependency. The token exchange always goes to Google's
   fixed token URL, never the `token_uri` written in the JSON, so a doctored key file cannot send the signed
   assertion elsewhere.
2. **An allow-list decides what pushes** (`push.PUSH_TYPES`). Today: `care_message_reply` only. A type not in the
   list never pushes, even if a producer asks for the `push` channel. Each entry carries its own fixed wording, so a
   push can never carry the in-app notice's text.
3. **The payload is fixed words and three data keys**:
   ```json
   {"message": {
     "token": "<device token>",
     "notification": {"title": "Your care team replied", "body": "Open MomCare to read it"},
     "data": {"type": "care_message_reply", "route": "/messages", "notification_id": "<uuid>"},
     "android": {"priority": "high", "notification": {"channel_id": "care_messages"}},
     "apns": {"payload": {"aps": {"sound": "default"}}}}}
   ```
   Urdu (`User.language == "ur"`): "آپ کی نگہداشت کی ٹیم نے جواب دیا" / "پڑھنے کے لیے MomCare کھولیں". Never the
   message, a name, a hospital or anything clinical: a lock screen is read by whoever holds the phone.
4. **Devices are per account, user-keyed, no RLS** (`PushDevice`, like `NotificationPreference`): about a phone,
   nothing clinical. Every API query filters `user=request.user`; the one exception is the registration lookup by
   token, which exists to move a token to the account registering it (a shared phone: the last account to register
   it receives its pushes; the other stops).
5. **Sign-out ends pushes.** A device remembers the sign-in (`AuthSession`) that registered it. `sessions.revoke()`
   deactivates that session's devices, so logout and "sign out that device" do. `revoke_all()` without a kept
   session (password change or reset, "sign out everywhere", `end_all`: suspension, account closure, family access
   revoked) deactivates every device of the account. "Sign out of all other devices" keeps the current phone.
6. **No credentials = off.** Without `DJANGO_FCM_SERVICE_ACCOUNT_JSON` the channel sends nothing, logs one INFO line
   per process, and never raises. Producers always ask for push; the deployment decides whether it happens.
7. **A push never breaks its producer.** Every failure (bad key, token endpoint down, FCM 5xx, a timeout) is caught,
   counted and logged as counts and HTTP status codes. FCM 404 or `UNREGISTERED` deactivates that device only. A 401
   drops the cached access token so the next push mints a new one. No retries: a push is a courtesy beside the
   in-app row, and a late one is worse than none.
8. **Queue**: job `push.send` through `enqueue()`, routed to the `email` queue (a short HTTP call like an email; no
   new worker service). Without a broker it runs inline, in the request, like every other job.
9. **Preferences**: a type muted in-app (`muted_in_app_types`) writes no in-app row, so it does not push.
   `care_message_reply` is not mutable today.

## API (app accounts only)

App accounts = `portals.APP_ONLY_ROLES` (patient, family member, NGO field worker). Every other account (hospital
staff, NGO portal, platform admin) gets 403; there is no superuser bypass. Throttle scope `push_devices`, 30 an hour
per account (`DJANGO_THROTTLE_PUSH_DEVICES`).

- `POST /api/my-push-devices/` `{"token": "<FCM token>", "platform": "android"|"ios"|"web", "app_version": "1.4.0"}`
  (`app_version` optional, up to 50 characters; token up to 512 characters of `A-Z a-z 0-9 _ : . -`).
  201 the first time this token is registered, 200 after (also when it moves from another account, or comes back
  after being deactivated). Body: `{"id", "platform", "app_version", "is_active", "last_seen_at", "created_at"}`,
  never the token. 400 on a bad field.
- `DELETE /api/my-push-devices/` `{"token": "<FCM token>"}`: 204 always (an unknown token, or another account's,
  changes nothing and says nothing); 400 without a token.
- `POST /api/auth/logout/` may also carry `"push_token"`: that device of this account is deactivated (the session's
  own devices are deactivated anyway).

The app should: register after every sign-in and whenever Firebase rotates the token (`onTokenRefresh`); call DELETE
(or pass `push_token` to logout) before signing out; create the Android notification channel `care_messages`; on a
tap, open `data.route` and mark `data.notification_id` read through `/api/my-notifications/{id}/mark-read/`.

## Adding another push later

1. Add an entry to `push.PUSH_TYPES`: English and Urdu title and body (fixed words, nothing from the event), the app
   route, the Android channel id (the app must create that channel).
2. Let its producer ask `notify(..., channels=(IN_APP, PUSH))`. The in-app row must be written first: its id is the
   `notification_id` the push carries.
3. Extend `test_other_notification_types_never_push` (it pins the list) and add a payload test with a marker.

Candidates named by the owner: the appointment reminder (`appointment_reminder`). Alerts are **not** candidates
without a separate decision: an alert is the care team's work, and family alerts have their own consent rules.

## Configuration

`DJANGO_FCM_SERVICE_ACCOUNT_JSON` (the whole key file as one value) and `DJANGO_FCM_PROJECT_ID` (optional; else the
JSON's `project_id`). How to get them: `DEPLOY.md`, "Push notifications to the app". Never in code, chat or
`.env.example` beyond the empty placeholders.

## Tests

`core/notifications/tests/test_push.py` and `modules/pregnancy/messaging/tests/test_push_on_reply.py`, with Google's
token endpoint and FCM faked at the HTTP layer (`core/notifications/tests/fcm_fake.py`: `httpx.post` replaced; the
service account is a real RSA key generated in the test, so signing runs for real). Fault-injected: putting the
notification's text into the payload fails the marker tests; removing the allow-list check fails the "other types"
test; removing the session hooks fails the four sign-out tests.

## Not done

- No delivery receipts or open tracking; no per-device history beyond `last_seen_at`.
- iOS needs an APNs key uploaded in the Firebase console (Project settings, Cloud Messaging) before iOS phones
  receive anything; nothing on the backend changes for it.
- Web push (`platform: "web"`) is accepted but the web portal registers nothing: staff accounts are refused.
