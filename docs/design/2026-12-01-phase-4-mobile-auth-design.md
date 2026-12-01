# Phase 4: Mobile app foundations: authentication, sessions, consents

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-4-mobile-auth` (stacked on Phases 0–3)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 4" (proposal P6, decision D22). Plan: this document.

## Goal

- The Flutter app signs in once and stays signed in safely, without browser cookies.
- Every sign-in is a visible, revocable **session**; a stolen-and-replayed refresh token ends its session.
- Every data-sharing feature has a recorded, per-purpose consent (D22) that later phases check.
- The live web portal's cookie flow is not changed.

## What was built

### 1. Mobile token mode (P6)
Triggered only by the request header `X-Client-Type: mobile` (`core/users/sessions.py::client_type_for`).

| Endpoint | Web (no header) — unchanged | Mobile |
|---|---|---|
| `POST /api/auth/login/` | `{access, user}` + HttpOnly cookie | `{access, refresh, user}`, no cookie |
| `POST /api/auth/patient/verify-email/` | `{detail, access, user}` + cookie | `{detail, access, refresh, user}`, no cookie |
| `POST /api/auth/refresh/` | reads cookie → `{access}` + new cookie | body `{"refresh"}` → `{access, refresh}` (rotated) |
| `POST /api/auth/logout/` | blacklists cookie token, clears cookie | body `{"refresh"}` (optional) |

Mobile refresh tokens live **30 days** (`MOBILE_REFRESH_TOKEN_LIFETIME`, env `DJANGO_MOBILE_REFRESH_TOKEN_DAYS`);
web keeps 7. The header changes only token delivery: permissions read the role, never the header
(tested: a nurse signed in through the app is still refused a hospital-admin route).

### 2. Sessions (`AuthSession`, users app)
One row per refresh-token family: `user`, `client_type` (web/mobile), `device_name`, `platform`, `app_version`,
`user_agent` (web), `current_jti`, `rotation_count`, `created_at`, `last_used_at`, `expires_at`, `revoked_at`,
`revoked_reason`. The session id is the **family id**; it travels in every refresh and access token as the
`sid` claim (`core/common/jwt_auth.py::issue_tokens_for(..., session_id=, lifetime=)`).

- **Rotation:** each refresh blacklists the old token, mints the next one in the same family and stores its
  jti as `current_jti` (row locked with `select_for_update`).
- **Replay detection (RFC 9700 §4.14.2):** a genuine (signature + expiry valid) refresh token of a live session
  whose jti is not `current_jti` has been used before → the session is revoked (`refresh_token_replayed`), its
  live refresh token blacklisted, and its access tokens refused. Checked both when simplejwt's blacklist
  already refuses the token (`handle_possible_replay`) and when it somehow does not (the jti comparison in
  `RefreshView`), so detection does not rest on the blacklist alone.
- **Access tokens die with the session:** `TenantAwareJWTAuthentication.authenticate` refuses a token whose `sid`
  session is revoked or missing (401 `code: session_revoked`). One primary-key read per request.
- **Password change and reset** revoke every session (`password_changed`) in addition to the existing
  blacklist of every outstanding token. A hospital suspended since sign-in revokes the session at refresh
  (`organization_access_denied`). Logout revokes the current session (`logout`).
- A web token cannot be refreshed as a mobile one (or the reverse): the session's `client_type` must match.
- **Tokens issued before this phase** (no `sid`) refresh once exactly as before; their replacement starts a session.

Endpoints (both collections; any signed-in role; always the caller's own sessions):
`GET /api/auth/sessions/` (`?include_revoked=true`), `POST /api/auth/sessions/{id}/revoke/`,
`POST /api/auth/sessions/revoke-all/` (`{"keep_current": true}` = "all other devices").

### 3. Mobile links
`MOMCARE_MOBILE_APP_LINK_BASE` (env `DJANGO_MOMCARE_MOBILE_APP_LINK_BASE`, default `momcare://`; empty = off;
an `https://…/` base gives universal/app links). `core/common/links.py::mobile_app_link()`.
- Forgot Password for a **patient**: `momcare://reset-password?uid=…&token=…`, with the web link kept underneath.
- Patient email-verification code: the email adds `momcare://verify-email?email=…&code=…` (the code still works alone).
- Staff (and hospital-admin) emails and the staff invite keep the web link only.

### 4. App support
- `GET /api/app/config/` (public): `minimum_supported_version`, `latest_version`, `update_required` /
  `update_available` (from the optional `X-App-Version` header), `features` (every switch listed, on only when
  named in `DJANGO_MOMCARE_APP_FEATURES_ENABLED`), `languages`, `consent_text_versions`, `mobile_refresh_token_days`.
- `language` (en/ur) on `GET /api/auth/me/`; `PATCH /api/auth/me/` changes it (only it — any other key is a 400).

### 5. Consents (D22)
`PatientConsent` (current answer, one per subject per purpose) + `PatientConsentEvent` (append-only history:
previous/new status, text version, who, how, optional note). Purposes: `family_alerts`, `ngo_band_programme`,
`emergency_location`, `document_storage`. `recorded_via` = `patient_app` | `staff`. `text_version` must be one of
`MOMCARE_CONSENT_TEXT_VERSIONS[purpose]` (last = current, default). The existing `Patient.consent_date` stays the
general enrolment consent.

- **Keyed on her account or her record:** `user` and/or `patient` (check constraint: at least one; unique per
  purpose on each). A woman not yet enrolled anywhere consents with `user` only (organization null) — needed for
  the NGO band programme before enrolment (D18, Phase 10). `onboard_from_join_request` links those rows to the
  new Patient and its hospital (`link_user_consents_to_patient`), after which the hospital sees them.
- **Shared check:** `core/patients/consents.py::has_consent(user_or_patient, purpose)` — true only when the
  latest answer is `granted`; never-asked and withdrawn are both "no"; an unknown purpose raises.
- **API:** mobile `GET /api/my-consents/`, `PUT|PATCH /api/my-consents/{purpose}/`; web
  `GET|POST /api/patients/{id}/consents/` (Record = 201 on change, 200 when unchanged) and
  `GET /api/patients/{id}/consents/history/`.

### 6. Postman
Mobile: `Auth` rewritten for body tokens (Login / Refresh / Logout send `X-Client-Type: mobile`; Login, Refresh and
Verify Email test scripts save `access_token` and `refresh_token`), `Update My Language`, and new folders `App`,
`My Consents`, `My Sessions` (last, because revoking ends the run's own session). Web: Auth notes + `Update My
Language`, `Patients → List Patient Consents / Record Patient Consent / List Patient Consent History`, `Sessions`.
`chain_ids.py` saves `auth_session_id` from List My Sessions (preferring a session other than the current one).

## Data model

| Table | Tenant path | RLS |
|---|---|---|
| `users_authsession` | user (not tenant data) | **No** — see Builder's call 3 |
| `patients_patientconsent` | `organization` (= patient's hospital; null before enrolment) | Yes, `organization/0036` |
| `patients_patientconsentevent` | `organization` (copied, filled in at linking) | Yes, `organization/0036` |

Migrations: `users/0006_authsession`, `patients/0026_patient_consent`, `organization/0036_patient_consent_row_level_security`.

## Builder's calls

1. **Session id = family id.** One UUID, carried as the `sid` claim. A separate `family_id` column would always
   equal the primary key.
2. **Track the family's current jti, not every jti.** Any signed, unexpired token with this `sid` whose jti is
   not `current_jti` is by construction an earlier member of the family (the signature covers `sid`), so the one
   column is enough to detect replay. Older jtis remain in simplejwt's `OutstandingToken` table.
3. **No RLS on `AuthSession`.** RLS here keys on the hospital (`app.current_org_id`); a session belongs to a
   user (platform admins and not-yet-enrolled patients have no hospital) and is read by the refresh call before
   anyone's hospital is known, so a hospital policy would either hide it or need a bypass everywhere. It holds no
   clinical data. Same choice as `OutstandingToken`, `EmailVerificationCode` and `PatientProfile`. Protection is
   app-level: every query starts at `filter(user=request.user)`, cross-user id → 404 (fault-injected), and
   `verify_rls.py` asserts the table has no policy so the decision cannot drift silently.
4. **Consent RLS on `organization_id` with null for pre-enrolment rows.** Hospitals never see a consent of a woman
   they have not enrolled; her own views read her rows under `bypass_rls()` filtered on her user id (the
   `PatientSelfView` pattern). Linking at onboarding makes them visible to that hospital.
5. **No grace window for concurrent refreshes.** Two refreshes racing with the same token: the second is a
   replay and ends the session (the row lock makes this deterministic). The app must serialise refreshes
   ("refresh once on a 401"). A grace window would let a thief who races the owner keep a session.
6. **Sliding 30-day mobile window, no absolute cap.** Every refresh restarts 30 days, so a phone used at least
   monthly stays signed in. An absolute cap can be added as one setting if wanted.
7. **Access tokens are checked against the session on every request** (one PK read), so "sign out everywhere"
   and replay revocation take effect at once rather than after up to an hour. The patient-list query ceiling
   test moved 18 → 19 for this.
8. **Replay answers with the same error the blacklist would** (`InvalidToken`, same handler), and the revocation
   is kept by clearing the transaction's rollback mark (`RefreshView._refuse`): nothing failed in the database.
9. **A web cookie token cannot become a mobile token** (session `client_type` must match the request), so the
   header cannot be used to lengthen a session or move a cookie token into script-readable storage.
   `X-Client-Type` is deliberately not added to CORS allowed headers (browsers have no use for it).
10. **`language` is added to `/auth/me/` only, not to `UserMeSerializer`,** so the login response the live portal
    parses is unchanged. `PATCH /auth/me/` accepts only `language`.
11. **Device info comes from optional body fields** (`device_name`, `platform`, `app_version`) on login/verify
    (and `app_version` on refresh); web sessions record a truncated `User-Agent`. No IP address is stored.
12. **Patient reset emails carry both links** (app first, web fallback) because many mail clients will not open a
    custom-scheme link; the web reset page works for any account.
13. **Consent text versions** are a per-purpose list in settings; the client may send any listed version (an app
    one release behind still records truthfully what it showed), default = latest. A new wording with the same
    answer is a recorded change.
14. **Recording the same answer twice adds no history** (history is of changes); the response says `changed`.
15. **Staff may record either answer** (a withdrawal can be given at the desk too); `recorded_via=staff` and
    `recorded_by` make the source visible to her in the app.
16. **Consent purposes are a fixed list in code**; `has_consent()` raises on an unknown purpose (a typo in a later
    phase must fail loudly, not read as "no").

## Deferred / not built in this phase

- **Consents inside the onboarding form** (`POST /api/patients/` with a `consents` array): staff use Record Patient
  Consent right after onboarding. Folding it in is a small follow-up once the portal form has the checkboxes.
- **Patient-side consent history endpoint** (she sees current state only; staff see the history).
- **Callers of `has_consent`**: none yet by design — Phases 6, 7 and 10 add them.
- **Platform-admin "revoke a user's sessions"** — Phase 9 (super-admin console) will call `revoke_all()`.
- **Push of `update_required` beyond the config endpoint**, and per-hospital feature switches (switches are global
  settings for now).
- **Universal-link hosting files** (`apple-app-site-association`, `assetlinks.json`) — frontend/hosting work if
  an `https://` base is chosen.

## Clinical sources

None: this phase adds no clinical numbers. (The 30-day mobile token life comes from proposal P6; replay handling
from RFC 9700 §4.14.2, "Refresh Token Protection".)

## Verification

- Tests added: `core/users/tests/api/test_phase4_sessions.py` (27), `core/patients/tests/api/test_phase4_consents.py`
  (15), `core/patients/tests/api/test_phase4_app_links.py` (3). Existing cookie-flow tests (`test_login`,
  `test_passwords`, `test_phase1_auth_hardening`, `test_auth_gate`) pass unchanged; `test_me.py`'s exact staff key
  set gained `language` (deliberate, documented there).
- **Fault injection** (protection removed → named test fails → restored):
  1. replay revocation (`handle_possible_replay` no-op) → `test_a_replayed_refresh_token_kills_the_whole_session`,
     `test_a_replay_on_the_web_ends_the_session_too` fail;
  2. the `current_jti` comparison in `RefreshView` → `test_a_rotated_token_that_somehow_escaped_the_blacklist_is_still_a_replay` fails;
  3. `my_sessions()` returning every user's sessions → `test_another_users_session_is_404_not_403` fails;
  4. the per-request revoked-session check → `test_revoke_one_session` fails;
  5. the client-type match → `test_a_web_token_cannot_be_turned_into_a_mobile_one` fails;
  6. `revoke_all` on password change → `test_changing_the_password_signs_out_every_session` fails;
  7. unscoped patient lookup in the consent view → `test_another_hospitals_patient_is_404` fails;
  8. `link_user_consents_to_patient` skipped at onboarding → `test_onboarding_makes_her_earlier_consent_visible_to_that_hospital` fails.
- `scripts/verify_rls.py`: consent tables fail closed and scope to one hospital; the pre-enrolment row is
  reachable only through the bypass; `users_authsession` has no policy (all checks OK).
- Exercised against `runserver` (dev database, `seed_api_check` patient account): mobile login → `{access, refresh,
  user}` with no `Set-Cookie`; refresh → new pair; List My Sessions → 1 current session with the device name;
  replaying the first refresh token → 403 `token_not_valid`; the newest refresh token then 403 and its access token
  401 `session_revoked`; web login still `{access, user}` + `refresh_token` cookie; App Config with
  `X-App-Version: 0.9.0` → `update_required: true`; `PATCH /auth/me/ {"language": "ur"}` → 200.
- Final checks (all green): `uv run pytest -q` → **2092 passed, 5 skipped**; `ruff check .` clean; `ruff format`
  clean; `mypy momcare_platform` no issues (475 files); `lint-imports` 2 kept, 0 broken;
  `makemigrations --check` no changes; `scripts/verify_rls.py` all OK.
- `scripts/api_check/full_local.sh --show-errors`: 166 ok, 28 4xx, and only the three expected ERRs
  (AI without a key: Enhance Monitoring Note Wording, Create/Review Platform Summary Template → 503). All new
  requests answer 2xx except `Revoke All Sessions` (401) in both collections: the run signs in once per role, so
  the `Revoke Session` before it ends the run's only session — the correct answer.
