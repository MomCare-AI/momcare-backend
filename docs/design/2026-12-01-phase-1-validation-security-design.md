# Phase 1: Validation and security hardening

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-1-validation-security` (stacked on Phase 0)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 1". Plan: this document.

## Goal

Every write endpoint rejects bad input with a clear field message, and the known holes are closed:
throttles that never applied, a suspended hospital that kept working for a week, staff data readable by
patients, public file URLs, PHI in logs, audit rows lost under RLS, and 500s on duplicates.

## What was built

### 1. Shared validators — `core/common/validators.py`
- Rule functions (Django `ValidationError`, one short message) for person names, places, organisation names,
  address lines, postal codes, registration/licence/serial numbers, national ID, phone, email (P4), labels,
  password shape, date of birth, LMP, `recorded_at`, gravida/para; the vitals plausibility table `VITAL_LIMITS`.
- `ValidatedFieldsMixin`: a serializer names its fields in `field_rules = {"first_name": "person_name", …}`; the
  rule is appended to the field's validators (existing `UniqueValidator`s kept), so errors come back under the
  field's own key. Fields with the `email` rule are lowercased.
- Applied to: hospital registration, patient self-registration, my-profile, staff invite / admin update /
  self-service update, secondary providers, patient onboarding and PATCH (blank `national_id` → NULL on PATCH,
  with a per-hospital duplicate check), pregnancy create/update (LMP, gravida/para), organisation profile,
  locations, devices (serial), clinical tags, status labels, note templates, patient statuses, reading create
  (vitals table + `recorded_at`). Passwords: 8-128, an uppercase letter and a digit, plus Django's validators, on
  register, patient register, change and reset.
- `first_name` / `last_name` columns widened 50 → 60 on `User` and `Patient` to match the 60-character rule.

### 2. The 500s
- **Duplicate phone at patient self-registration** → 400 on `phone` (platform-wide check under the bypass, the
  same way staff/registration already did; an abandoned unverified signup with the same email is excluded).
- **MRN uniqueness under RLS** → MRN is now unique **per hospital** (`unique_mrn_per_organization`,
  case-insensitive), checked inside the caller's hospital.
- **Employee-id probe under RLS** → the "is this id taken" probe runs under `bypass_rls()` (returns only a bool).
- **Any IntegrityError** that slips past the serializers → 409 `{"detail": …, "code": "conflict"}` from the
  project exception handler, transaction marked for rollback, database message never echoed.

### 3. Auth hardening
- `ScopedRateThrottle` now actually applied (`throttle_classes = AUTH_THROTTLES`) to register, patient register,
  OTP verify/resend, forgot/verify/reset password, change password; login has its own `auth_login` scope.
- Per-email failed-login limiter (`core/common/throttling.py`), failures only, hashed cache key.
- Organisation status on **refresh** (403 + cookie cleared + token blacklisted) and **per request** in
  `TenantAwareJWTAuthentication` (401, `code: organization_access_denied`), cached
  `ORG_STATUS_CACHE_SECONDS` and cleared by a `post_save` signal on `Organization` (`organization/access.py`).
- Staff and secondary-provider routes are hospital-staff only: a patient gets **404** (`HospitalPortalView`).
- `POST /api/staff/{id}/resend-invite/`; `email_sent` in the staff-create response.
- Invitation link lifetime: own token generator (`users/tokens.py`, separate salt) valid for
  `STAFF_INVITE_TIMEOUT` (72 h); the email states the real number. Accepted only while the account has never set
  a password.

### 4. Private files
`DatabaseStorage.url()` now returns `/media/db/<name>?token=<signed>`; the download view refuses no token (401)
and a forged / other-file / expired token (404), serves with `Cache-Control: private, max-age=…`, `nosniff` and a
sandbox CSP. Staff photos and the licence image keep working because every API response mints a fresh link.

### 5. PHI out of logs
`RequestLoggingMiddleware` logs `request.path` (no query string); the gunicorn access log in the `Procfile` uses
`%(U)s` (path only); Sentry gets a `before_send` that strips the query string and body.

### 6. Audit coverage
`_PHI_PREFIXES` adds care plans, care-plan preferences, monitoring sessions/notes, patient statuses, patient
requests, risk bulk review, devices, my-profile, my-requests, my-care-plans (`my-readings|risk|…` were already
under `/api/pregnancies`). The row is written in its own transaction **inside the caller's tenant context**
(before, it ran after the request transaction ended and RLS refused it in production); callers with no hospital
(pre-approval patient, platform admin, anonymous) use the bypass for that single INSERT.

### 7. `GET /api/meta/validation-rules/`
`rules_payload()` built from the same constants the validators use. Public; `meta` throttle scope.

### 8. Structured global addresses (D23)
- New app `core/geo` (label `geo`): `Country` (ISO alpha-2 PK, name, alpha-3) and `AdminArea` (country, level 1/2,
  parent, name, code, geonames_code, subdivision_type, source). **Reference data: no organisation, no RLS.**
- `AddressMixin` gains `country_code` (ISO alpha-2), `admin1`, `admin2` (FK → `AdminArea`, PROTECT) on User,
  Organization, Location, Patient; the free-text lines stay. `AddressMixin.save()` keeps code and name in step for
  every writer (whichever changed since load wins; an unrecognised name keeps its code).
- `StructuredAddressMixin` (`geo/addresses.py`) on every address-writing serializer: accepts `country_code` or a
  `country` name (exact, case-insensitive, plus the form's short names), checks `admin1`/`admin2` level, country and
  parent, fills a blank `state` from `admin1`, and reports a missing country/state with the other missing fields.
- Data: migration `geo.0002` loads all 249 ISO 3166-1 countries and 5,044 ISO 3166-2 subdivisions (from
  `pycountry`), plus 20 Pakistan districts; `geo.0003` backfills `country_code` on the four tables and prints any
  unmatched texts. `manage.py load_admin_areas` reloads ISO, imports GeoNames `admin1CodesASCII.txt` /
  `admin2Codes.txt` from a path or URL (matching provinces by name to the ISO rows instead of duplicating), seeds the
  Pakistan districts, and `--report-unmatched` lists free-text countries with no ISO match.
- `region_for_country()` is now a code lookup (`_BY_CODE`, derived from the name table so they cannot disagree);
  `region_for_country_name()` keeps the name lookup. The frontend-agreement tests still parse
  `../frontend/src/features/hospital-onboarding/…` relative to the working directory and are **skipped exactly as
  before** when that checkout is absent (it is absent here).
- Pickers: `GET /api/meta/countries/?search=`, `GET /api/meta/admin-areas/?country=&level=&parent=&search=`.

### Also fixed (found while building)
- **`bypass_rls()` leaked.** `SET LOCAL` survives a released savepoint, so a bypass opened inside a request (for a
  uniqueness check) stayed on for the rest of that request. It now restores the previous value on exit
  (proved with `psql` and a test).
- `scripts/verify_rls.py`'s AI-template check compared for equality and failed whenever the database held the
  migration-seeded platform template; it now checks a subset.

## Data model changes
| Table | Change |
|---|---|
| `geo_country`, `geo_adminarea` | new reference tables (no RLS) |
| `users_user`, `organization_organization`, `locations_location`, `patients_patient` | + `country_code`, `admin1_id`, `admin2_id` |
| `patients_patient` | `mrn` no longer globally unique; + `unique_mrn_per_organization (lower(mrn), organization)` |
| `users_user`, `patients_patient` | `first_name`, `last_name` varchar 50 → 60 |

## Endpoints
| Method | Path | Collection(s) |
|---|---|---|
| GET | `/api/meta/validation-rules/` | web + mobile (`Meta → Get Validation Rules`) |
| GET | `/api/meta/countries/` | web + mobile (`Meta → List Countries`) |
| GET | `/api/meta/admin-areas/` | web + mobile (`Meta → List Admin Areas`) |
| POST | `/api/staff/{id}/resend-invite/` | web (`Staff → Resend Staff Invite`) |
| changed | every write endpoint above; staff create adds `email_sent`; refresh/per-request org check; `/media/db/` | descriptions updated |

## Builder's calls
1. **P4 email rule adopted**: RFC 5322 dot-atom local part (no leading/trailing/double dot), DNS labels + a
   letter TLD, ≤ 254, stored lowercase. No Gmail dot/`+tag` merging (that was the rejected alternative).
2. **Vitals table = the frontend's** (`vitalLimits.ts` / the frontend's request doc): systolic 50-300, diastolic
   20-200, HR 20-250, temp 80-115 °F, Hb 2-25, glucose 20-800, scores 0-10, age 10-60. Changes vs the old backend:
   systolic min 40→50, HR max 300→250, Hb max 24→25, glucose max 600→800. Reason: the roadmap says "mirror the
   frontend exactly", the portal already enforces those numbers, and the rules endpoint now keeps them identical.
   These are plausibility limits, not clinical thresholds (no clinical source claimed; **not reviewed by an
   obstetrician**).
3. **Invite link lifetime 72 h** (`DJANGO_STAFF_INVITE_TIMEOUT_HOURS`), own token salt; reset link stays 1 h.
4. **Signed file link lifetime 15 minutes** (`DJANGO_SIGNED_FILE_URL_MAX_AGE_SECONDS`); token = the credential
   (an `<img>` cannot send a bearer header); the scope check is where the link is minted.
5. **Throttle rates**: `auth_sensitive` 10/min/IP, `auth_login` 30/min/IP (a hospital behind one NAT),
   login failures 5 per email per 15 min (failures only), `meta` 120/min/IP. All env-overridable.
6. **Org status cache 30 s**, cleared on `Organization.save()`; `queryset.update()` waits for expiry.
7. **Org-status refusal codes**: refresh → 403 with `org_status` (matches login); per request → 401 so clients
   take their normal refresh-then-sign-out path.
8. **Patient on staff routes → 404**, not 403 (roadmap "done when"; nothing to find, not something forbidden).
9. **MRN unique per hospital** instead of platform-wide (the only way to check it without reading past RLS; two
   hospitals numbering from 0001 is normal). The old test asserting platform-wide uniqueness was rewritten.
10. **Address dataset**: GeoNames was not reachable from the build machine (proxy 403). Shipped ISO 3166-1/3166-2
    from `pycountry` (LGPL data from Debian `iso-codes`) in a migration; GeoNames is a loader command.
    **GeoNames licence checked: CC BY 4.0** — use allowed with attribution, which `List Admin Areas` returns in
    `attribution`. District seed limited to 20 Pakistan districts named in each province's district list; codes left
    blank rather than guessed.
11. `country` is still accepted as a name (exact match) so current clients keep working; the stored truth is
    `country_code`. Unknown names are a 400, never a fuzzy guess (it decides the model region).
12. The emergency contact's *relation* uses the person-name rule, as the frontend's request document specifies.
13. Organisation names are strict: the frontend's character set excludes "—" (an existing test used one and was
    changed to "-").
14. Test LMPs that were fixed calendar dates were changed to "today minus N weeks": with the 44-week rule they
    would have started failing on their own around 10 Dec 2026.

## Deferred / not built in this phase
- **GeoNames districts for every country** — needs the files on the server (`manage.py load_admin_areas
  --geonames-admin1 https://download.geonames.org/export/dump/admin1CodesASCII.txt --geonames-admin2 …admin2Codes.txt`).
  Not run here (no network to GeoNames). The loader is tested with fixture files.
- **Unit conversion (mmol/L, g/L) for every country** (the second half of D23): belongs with the data-bounds work
  in Phase 3; not started.
- **Object storage** for private files: files stay in Postgres (`FileBlob`); Phase 6 moves them.
- **Audit rows for non-PHI admin routes** (locations, staff, tags) — not in the roadmap list; not added.
- **`practicing_since` not-in-future** and per-field rules on free-text fields (`qualifications`, `affiliation`,
  notes) — left with their length limits only.
- The **RLS behaviour of the audit write and the employee-id probe** cannot be exercised by pytest (local role
  bypasses RLS); verified with `scripts/verify_rls.py` (audit insert accepted in context, refused without; the
  same MRN in two hospitals).

## Clinical sources
No clinical threshold was added or changed. The vitals table is a plausibility (data-entry) filter adopted from the
frontend team's published table; LMP ≤ 44 weeks and gravida/para ranges are the frontend's request document. Not
reviewed by an obstetrician.

## Verification
- `uv run pytest -q -p no:cacheprovider --create-db` → `1804 passed, 4 skipped` (1617 before this phase; the 4
  skips are the frontend-agreement tests, skipped as before because the frontend checkout is not beside the repo).
- `ruff check .` → all checks passed; `ruff format --check` → formatted; `mypy momcare_platform` → no issues in
  439 files; `lint-imports` → 2 kept, 0 broken; `makemigrations --check --dry-run` → no changes.
- `scripts/verify_rls.py`: all checks pass, including the three new ones.
- **Fault injection** (protection removed → named test fails → restored → passes): field rule on patient
  `first_name`; `throttle_classes` on Forgot Password; per-request org check in `TenantAwareJWTAuthentication`;
  org gate in `RefreshView`; staff-only check in `HospitalPortalView`; token check in `file_blob_download`;
  the restore in `bypass_rls()`; path-only request logging; the IntegrityError → 409 mapping; the per-email login
  limiter. Results are listed in "Fault-injection log" below.
- Exercised against `runserver`: see "Manual run" below.

### Fault-injection log
Each protection was removed, the named test run (it failed), the file restored with `git checkout`, the test run
again (it passed):

| Protection removed | Test that failed |
|---|---|
| `person_name` rule on `PatientCreateSerializer.first_name` | `test_a_patient_named_123_is_refused` |
| `throttle_classes = AUTH_THROTTLES` on Forgot Password | `test_auth_sensitive_endpoints_are_rate_limited_per_ip` |
| per-request org check in `TenantAwareJWTAuthentication` | `test_a_suspended_hospital_is_refused_on_its_very_next_request` |
| org gate in `RefreshView` | `test_a_suspended_hospital_cannot_refresh` |
| `IsHospitalStaff` check in `HospitalPortalView` | `test_a_patient_gets_404_on_staff_routes` |
| token check in `file_blob_download` | `test_a_forged_or_borrowed_token_is_404` |
| the restore at the end of `bypass_rls()` | `test_bypass_does_not_outlive_its_block_inside_a_transaction` |
| path-only request logging | `test_request_logs_print_the_path_without_the_query_string` |
| IntegrityError → 409 mapping | `test_an_integrity_error_that_slips_through_is_a_409_not_a_500` |
| per-email login limiter | `test_login_locks_one_account_after_repeated_failures_from_anywhere` |
| phone check at patient self-registration | `test_duplicate_phone_at_patient_self_registration_is_a_400` |
| `/api/care-plans` audit prefix | `test_phase1_phi_routes_are_audited` |
| the vitals table (HR max back to 300) | `test_the_vitals_table_is_the_frontends` |
| district-in-province check | `test_a_district_must_belong_to_the_province_and_country` |

Not fault-injectable under pytest (the local role bypasses RLS): the employee-id probe's bypass and the audit
write's tenant context — covered by `verify_rls.py` instead.

### Manual run (`runserver`, 1 Dec)
- `GET /api/meta/validation-rules/` → 200, the rules object; `GET /api/meta/countries/?search=pak` → `PK Pakistan`,
  `has_admin_areas: true`; `GET /api/meta/admin-areas/?country=PK&level=1` → 7 ISO areas.
- `POST /api/organization/onboard/` with `first_name "123"`, a weak password, `org_name "!!"`, licence `"P"` and
  phone `1111111` → 400 with one message under each of those fields (a double email message seen here was then
  fixed: P4 replaces Django's own email validator instead of running beside it).
- `GET /media/db/staff/x.jpg` → 401; `?token=forged` → 404.
- Note: the *development* server's own `django.server` access line still prints the query string; production
  serves through gunicorn with the path-only format in the `Procfile`.
