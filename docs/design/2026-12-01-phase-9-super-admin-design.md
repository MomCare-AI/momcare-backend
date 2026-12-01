# Phase 9: Super-admin console

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-9-super-admin` (stacked on Phases 0–8)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 9" (decision D25). **Contract:** the frontend's
`momcare_web/docs/super-admin-dashboard-plan.md` §4 and the rule tables in
`src/features/platform-admin/repositories/platformAdminRepository.ts`. Plan: this document.

## Goal

The `/platform` console in the frontend runs on real data: hospital review with rules, decision history and emails,
the licence scan, deactivation requests, the organisations directory, an activity log, overview metrics, user
governance, system health, and two-factor sign-in for platform admins. Aggregates only — never patient data.

## What was built

All console views live in `core/platform_admin/api/console_views.py` and share one base, `PlatformConsoleView`:
`IsAuthenticated + IsPlatformAdmin`, and the whole dispatch runs in `bypass_rls()` (cross-tenant by design, the
sanctioned path Django admin and `escalate_alerts` use). Every hospital role and patients get **403**, anonymous
**401**. There is no tenant to scope to (no hospital token passes the role check), so the protection is the role
check plus the "no clinical data" rule below.

### 1. Hospital review (`/api/platform-admin/hospitals/`)

- `GET hospitals/` (`?status=` one or comma-separated, `?search=` name/email/licence/owner email/city, `?is_active=`,
  `?country_code=`, `?ordering=`, `DefaultPagination` + `StableOrderingFilter`), `GET hospitals/{id}/` (owner, contact,
  address, licence, review stamp, counts, deactivation state, `available_actions`, `reason_required_actions`, the
  full `decisions` history).
- `POST hospitals/{id}/approve|reject|suspend|reactivate/` with `{note}`. The rules live in one place,
  `core/organization/review.py` (`decide`), mirroring the frontend's tables exactly:
  pending → approved | rejected; approved → suspended; suspended → approved; rejected → nothing. Reject and
  suspend need a reason (400 `reason_required`); anything else is 400 `invalid_transition`. The row is locked
  (`select_for_update`) for the decision.
- `Organization.set_review_status` stays the single writer both paths end in. It now always replaces `review_note`
  with this decision's note (never a stale reason), creates the default Location on approval (unchanged), and **on a
  genuine change only** sends one email and appends one `OrganizationDecision` row. New emails:
  `send_hospital_suspended` (with the reason) and `send_hospital_reactivated` (the approval email told a new
  hospital to start onboarding staff — wrong for a lifted suspension). All go through the Phase 2 queue (`_send`).
- **Django admin refactored onto the same service**: the bulk Approve and the new "Lift suspension" actions call
  `platform_admin.services.decide_hospital`; reject/suspend are made on the hospital's edit page, whose form
  (`OrganizationAdminForm`) applies the same transition table and requires a new reason in the review note. The bulk
  Reject/Suspend actions were removed (a bulk action cannot ask for a reason). Deactivation-request admin actions
  call the same service as the API too, so they land in the audit log.
- **Suspension locks out at once**: verified, not rebuilt — Phase 1's per-request check in
  `TenantAwareJWTAuthentication` reads the status through a cache that `Organization`'s `post_save` clears; a test
  shows a token issued before the suspension gets 401 `organization_access_denied` on its very next call.

### 2. Hospital licence image

- Stored through the Phase 6 media module as a `MediaAsset` of the new category `hospital_licence` (bytes checked by
  magic number, EXIF stripped, private storage, organisation-owned, attached at once so it never expires); pointed
  to by the new `Organization.license_document`. The old `license_image` column (never wired) stays untouched.
- **At registration**: `POST /api/organization/onboard/` accepts multipart with an optional `license_image` file;
  a refused file refuses the whole application (one `bypass_rls()` block, rolled back). JSON still works.
- **On the profile**: `GET|POST /api/organization/me/license-image/` (view: any member; upload/replace:
  hospital_admin). A replacement soft-deletes the old scan (kept as a record).
- **Platform admin**: `GET /api/platform-admin/hospitals/{id}/license-image/` returns a 5-minute signed link
  (`media/links.py`, every mint written to `AuditLog`). `OrganizationSerializer` gains `has_license_image` and
  `license_image_uploaded_at` (never a URL).

### 3. Deactivation requests

`GET deactivation-requests/` (`?status=`, `?organization=`, `?search=`), `GET deactivation-requests/{id}/`,
`POST .../approve/` (deactivates the hospital in the same transaction — nobody there can sign in) and
`POST .../dismiss/`, both with an optional `{note}`; a request that is no longer pending → 400 `already_decided`.
Reuses the existing model and `approve_/dismiss_deactivation_request` services.

### 4. Organisations directory and activity log

- `GET organizations/` — approved and suspended organisations (contract §6.3), with `location_total`, `staff_total`,
  `patient_total` (subquery counts; integers only), `?status=`, `?is_active=`, `?search=`, `?ordering=`;
  `GET organizations/{id}/` is the hospital page.
- `GET activity/` — the new append-only **`PlatformAuditLog`**: every platform-admin action (hospital decisions,
  deactivation decisions, user governance, two-factor changes, AI config changes), from the console *or* Django
  admin. Filters: `?action=` (exact or prefix, e.g. `hospital`), `?target_type=`, `?organization=`, `?actor=`,
  `?target_id=`, `?since=`/`?until=`, `?search=`.
- `GET applications/` — the unified inbox row shape the frontend's Applications page uses (`key`, `type`, `id`,
  `name`, `location`, `identifier`, `submitted_at`, `reviewed_at`, `status`, `status_label`, `group`); hospitals
  only until Phase 10A (`?type=ngo` → empty page). This is the **NGO hook**: Phase 10A adds
  `platform-admin/ngos/...` and merges NGO applications into these rows (a comment marks the place in
  `api_router.py`). No NGO models here.

### 5. Overview (`GET overview/`)

Hospitals by status (+ total, deactivated), pending applications and deactivation requests, 12 months of growth
(registered per month, of which now approved), `active_patients`, `readings_today`, `alerts_today`, `open_alerts`,
accounts by role, the five newest applications and activity rows. "Today" = since 00:00 **UTC**. `ngos: null` with
`ngos_note` until Phase 10A. Models in `modules/` are reached through `apps.get_model` (core → modules stays clean).

### 6. User governance (`/api/platform-admin/users/`)

`GET users/` (search name/email, `?role=`, `?organization=`, `?is_active=`, `?ordering=`) — identity fields only:
id, email, names, role, organization, `is_active`, `last_login`, `created_at`. `GET users/{id}/` adds
`active_sessions`, `mfa_enabled`, `is_platform_admin`. Actions (`{reason}`):

- `suspend` (reason required): `is_active=False` + every session and refresh token ended (`sessions.end_all`);
- `reactivate`;
- `force-password-reset`: emails the owner the normal reset link (`users/passwords.py::send_reset_link`, now shared
  with Forgot Password) and ends every session. **Never sets, clears or shows a password** (AGENTS.md);
- `revoke-sessions`: ends every session (Phase 4 `AuthSession` + the simplejwt blacklist).

### 7. Device models and the safety-net reference

Device models (Phase 5) were already at `/api/platform-admin/device-models/` and stay there. The safety-net
reference is the existing public `/api/meta/safety-thresholds/`; the Postman folder "Platform Admin — Safety Net
Reference" points at it (no alias: see Builder's calls).

### 8. System health (`GET system-health/`) and settings (`GET settings/`)

Reuses `core/common/health.py`'s checks, adding: database latency, **queue depths** (`LLEN` of `default`, `ai`,
`email`, `ocr` on the broker; `"not configured"` without Redis, `"unavailable"` when it does not answer), the worker
and escalation heartbeats, a new **OCR worker heartbeat** (task `ocr.heartbeat` routed to the `ocr` queue by name,
scheduled only when `DJANGO_MOMCARE_OCR_HEARTBEAT=true`), the AI provider's last call, and `recent_failures` (failed
emails and failed OCR jobs in 24 h, counted from tables). `errors.recent_count` is **null**: the API stores no
application errors (logs, and Sentry when `SENTRY_DSN` is set). `settings/` shows the read-only switches
(MFA required, alert emails, strict onboarding, default confidence threshold, background jobs, media storage).

### 9. Two-factor sign-in (TOTP, RFC 6238) — `core/users/mfa.py`, `core/users/api/mfa_views.py`

- **Library**: `pyotp` 2.12.2 (`uv add pyotp` worked). Checked against the RFC 6238 appendix B SHA-1 vectors.
- **Enrolment** (platform admins only, `IsPlatformAdminAccount`): `POST /api/auth/mfa/setup/` → secret +
  `otpauth://` provisioning URI; `POST /api/auth/mfa/confirm/ {code}` → on, ten single-use recovery codes returned
  once (SHA-256 hashed; 64 random bits each), this session marked verified, every other session signed out.
  `GET /api/auth/mfa/`, `POST /api/auth/mfa/recovery-codes/ {code}`, `POST /api/auth/mfa/disable/ {password, code}`.
- **Login step-up**: for an account with a confirmed device, `POST /api/auth/login/` returns 200
  `{mfa_required: true, mfa_token, mfa_methods, expires_in}` and **no tokens**. `POST /api/auth/mfa/verify/
  {mfa_token, code | recovery_code}` returns the normal sign-in response and marks the new `AuthSession`
  `mfa_verified`. The token is signed (`django.core.signing`), 5 minutes, single use (nonce remembered in the cache),
  and bound to the client type. Each TOTP time step is accepted once (`last_used_step`); ±1 step of drift. Wrong codes
  count as failed sign-ins (`LoginFailureLimiter`), so they lock like wrong passwords.
- **Enforcement**: per account once enrolled (the step-up). `MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`
  (`DJANGO_MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`, **default False everywhere, production included**) makes
  `IsPlatformAdmin` also require the request's session to be `mfa_verified` — every platform-admin endpoint (console,
  AI config, device models) answers 403 `code: mfa_required` until the admin enrols (confirming marks the current
  session) or signs in with a code; the enrolment endpoints stay open. With it off, the live demo's platform admin
  keeps working with a password, as today.
- Platform-admin actions go to `PlatformAuditLog` (`mfa.enabled`, `mfa.disabled`, `mfa.recovery_codes_regenerated`,
  `mfa.recovery_code_used`).

### 10. How platform admins are created

Not through the API, on purpose: `uv run python manage.py createsuperuser` (the manager gives a superuser the
`platform_admin` role and no organisation), or Django admin → Users (role `platform_admin`, organisation empty).
A platform admin cannot suspend, reset or sign out itself or another platform admin from the console (403
`own_account` / `protected_account`); those accounts are managed in Django admin.

### Data / migrations

| Table | Owner path / RLS | Notes |
|---|---|---|
| `organization_organizationdecision` | `organization_id`, tenant policy (fail-closed) | append-only: model guard + `BEFORE UPDATE OR DELETE` trigger (`momcare_refuse_change()`) |
| `platform_admin_platformauditlog` | **platform-only** policy (bypass only, no tenant clause) | append-only trigger; actor/target snapshots |
| `users_totpdevice`, `users_mfarecoverycode` | **platform-only** policy | read only via `core/users/mfa.py` under `bypass_rls()` |
| `organization.license_document` | FK → `media_mediaasset` (media RLS on `organization_id`) | |
| `users_authsession.mfa_verified` | (no RLS by design, Phase 4) | + three revoke reasons |
| `media_mediaasset.category` | — | + `hospital_licence` (excluded from patient-document uploads) |

`core.platform_admin` is now an installed app (it has a table). Migrations: `organization 0041–0042`,
`platform_admin 0001–0002`, `users 0007–0008`, `media 0003`. `scripts/verify_rls.py` covers all four new tables.

## Clinical sources

None: this phase introduces no clinical number. The overview shows counts only. The thresholds the console's
safety-net reference displays are Phase 3's, with their sources; still **not reviewed by an obstetrician**.

## Builder's calls

1. **A rejected hospital is final** (re-apply), following the frontend's `HOSPITAL_TRANSITIONS` and its decision D5,
   over the roadmap's "rejected → approved only by explicit re-review". One rule on both sides; a mistaken rejection
   is undone by registering again, which is also the honest record. Recorded in `review.py`'s docstring.
2. **Reason rules in the service, not the serializer** (contract D3): Django admin cannot bypass them. Bulk
   reject/suspend admin actions were removed because they cannot ask for a reason.
3. **Emails**: one per genuine change — approved, rejected (with reason), suspended (with reason, new), reactivated
   (new, "access restored"). Deactivation-request decisions send no email (not asked for; shared Resend quota).
4. **History written in `set_review_status`**, so every path (console, admin, a data fix) leaves a row; actions that
   bypass the rules are recorded as `status_change`, never disguised as a reviewed decision.
5. **Append-only enforced in the database** (trigger), not only in the model: a queryset `.update()` or raw SQL is
   refused too. Actors are `PROTECT` FKs plus an email snapshot.
6. **Platform audit log is platform-only under RLS** — a hospital never sees rows even about itself.
7. **Licence scan through the Phase 6 media module** (not the legacy `DatabaseStorage` column): one document system,
   signed 5-minute links, EXIF stripping, audit of every link. A replacement soft-deletes the old scan.
8. **Activity = `PlatformAuditLog`** (every platform-admin action, any path); the per-hospital decision history is
   on the hospital page. Two sources, two purposes; the audit row links the decision id in `metadata`.
9. **"Today" is the UTC day** for the overview — one fixed boundary for a platform spanning time zones.
10. **No platform-admin alias for safety thresholds**: the contract does not ask for one and the public endpoint
    is already the single source (P5); a second URL would be a second thing to keep equal.
11. **User governance guard**: no action on your own account or on any platform admin/superuser (403). One
    compromised admin cannot lock out the others; those accounts are handled in Django admin.
12. **Force password reset leaves the password as it is** (AGENTS.md: never set someone's password). It signs the
    account out and emails the link; suspend as well when the old password must stop working at once.
13. **TOTP: yes** (delegated). Platform admins only; `pyotp`; recovery codes SHA-256 (high-entropy, so no slow hash
    needed); secrets stored in plain base32 behind platform-only RLS (encryption at rest deferred, see below).
14. **MFA requirement is off by default in every environment** and per account once enrolled, so no deploy can
    lock out the live demo admin. The flag is checked inside `IsPlatformAdmin`, which also covers the AI-config and
    device-model endpoints built in earlier phases.
15. **MFA state lives on the session** (`AuthSession.mfa_verified`), read through the token's `sid`, not as a JWT
    claim: it survives refresh rotation without copying claims forward, and confirming enrolment can mark the
    current session without reissuing tokens. Confirming or disabling signs out the account's other sessions.
16. **Login with MFA answers 200 with `mfa_required`** (not 401/403): the password was right; the client must take a
    second step. Accounts without MFA get exactly the old response, so the live portal is unaffected.
17. **Console views wrap `dispatch` in `bypass_rls()`**; `bypass_rls()` no longer runs its restore query when the
    block was marked for rollback without raising (DRF does this on a 4xx), because the savepoint rollback already
    undoes the `SET LOCAL`. Tested: a refused decision leaves no bypass behind.
18. **OCR worker heartbeat opt-in** (`DJANGO_MOMCARE_OCR_HEARTBEAT`): with a broker but no OCR worker, a scheduled
    heartbeat would pile up in Redis.
19. **A read-only `settings/` endpoint** for the frontend's Settings screen (switches are environment variables).

## Deferred / not built in this phase

- **NGO review** (models, endpoints, documents): Phase 10A. The hooks are the `applications/` row shape, the
  `ngos: null` overview fields, `organization_type` on rows, and the reserved `platform-admin/ngos/` place.
- **Recent application-error count**: null; the API stores no errors. A count would need the Sentry API (a token and
  a third-party call) or an error table — Phase 13 (operations).
- **Encryption at rest for TOTP secrets** (needs a key-management decision; `cryptography` is not a dependency) —
  Phase 13. Mitigated by platform-only RLS and the secret being shown once.
- **Two-factor for hospital roles**: not asked for; the model is per-user, so it can be opened up later.
- **Deactivate / reactivate a hospital directly from the console** (without a request): still Django admin; the
  contract lists only request approve/dismiss.
- **Emails for deactivation decisions** and for "more information needed": not in scope (quota).
- **Reviewer vs super-admin split** (contract D2): one `platform_admin` role, as the roadmap decided.
- Frontend work (replacing `platformAdminRepository.ts` sample data, the MFA screens): frontend repository.

## Verification

- **Tests**: 98 new test cases — hospital review 41 (every allowed transition and every refused one,
  parametrised from the table; reason rules incl. whitespace; one email per genuine change over a whole lifecycle;
  default location; owner sign-in after approval; immediate lock-out on suspension; history and non-stale note;
  append-only at the database; the Django admin form and bulk action through the same rules; list/filter/order/page),
  access and data 15 (every console URL refused for hospital_admin, provider, nurse, care_manager and patient with
  403 and for anonymous with 401; **no clinical key or value in any console response** with a hospital full of
  clinical data; deactivation approve/dismiss; activity filters; directory; overview; health; a 4xx leaves no
  bypass behind), users 10, licence 7, two-factor 25 (RFC 6238 vectors, drift, enrolment, step-up, single-use
  code/token/recovery code, lock-out after wrong codes, client binding, the required setting, disable,
  regenerate, platform-only policy). Full suite (`--create-db`): **2441 passed, 5 skipped** (4 min 10 s).
- **Fault injection** (scratch script; each protection removed → its test failed → restored → passed), 24 checked:
  transition table; reason required; no re-notify on a repeated status; suspension email; stale note replaced;
  console gated `IsPlatformAdmin`; the `bypass_rls()` rollback fix (without it a 4xx raised in the console became a
  500); no clinical data (a patient-id list injected into the hospital page); governance guard; suspend ends
  sessions; deactivation decided once; admin form rules; licence upload hospital_admin only; refused licence refuses
  the application; MFA login step-up; TOTP step once; `mfa_token` single use; recovery code single use; wrong codes
  count as failures; client-type binding; the MFA-required check in `IsPlatformAdmin`; enrolment platform-admin
  only; disable needs the password; and the **append-only triggers** (removed from the migrations, test database
  rebuilt → the rewrite test failed → restored and rebuilt → passed).
- **RLS**: `uv run python scripts/verify_rls.py` — all checks passed, including
  `organization_organizationdecision` (unscoped 0, hospital A exactly its own 1), the three platform-only tables
  (unscoped 0, scoped to hospital A 0 even for a row naming A, bypass sees them) and the append-only triggers
  refusing an UPDATE even through the bypass, as the restricted role.
- **Running server**: `scripts/api_check/full_local.sh --show-errors` (fresh database, `runserver`, newman, seed
  extended): every request in the ten `Platform Admin — …` folders and the Organization licence requests answered
  2xx (298 ok in both collections). The only ERR lines are the three documented AI 503s without an OpenRouter key
  (Enhance Monitoring Note Wording, Create/Review Platform Summary Template) — no new ERR lines.
- `ruff check .`, `ruff format`, `mypy momcare_platform` (660 files), `lint-imports` (2 kept),
  `makemigrations --check --dry-run`: clean.
