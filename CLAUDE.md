# CLAUDE.md

Guidance for Claude Code / any AI agent on this repo. **This is the condensed version.**
The full original (all history, reasoning, reversals, Neuro_RPM comparisons) is preserved
unchanged in [`docs/CLAUDE-reference.md`](docs/CLAUDE-reference.md) — read the relevant
section there *before* changing anything listed under "Read the reference before…" below.
Method/workflow rules are in `AGENTS.md`. Plan/status: `docs/design/2026-12-01-backend-roadmap-design.md`
(the phased roadmap and its progress tracker). Deploy: `DEPLOY.md`.

**New chat? Read [`docs/HANDOFF.md`](docs/HANDOFF.md) first**: the owner's standing rules (no AI co-author lines,
no secrets, commit identity, merge and live-check routine), what is done (Phases 0–23, all live), the Railway
production setup and how to operate it, and what is left. Keep it up to date at the end of each piece of work.

## Overview

`momcare_platform` is a **backend-only, API-only** Django suite for maternal-health B2B SaaS.
Hospitals register, then onboard their own staff and patients. No server-rendered UI (only
Django admin + Swagger). A separate SPA frontend talks to `/api/`. Follows the Universal
Modular Monolith Blueprint (sibling reference project: Neuro_RPM).

## Tenancy — read before touching any model

**Shared-schema multi-tenant**: many hospitals, one DB. `Organization` = one row per hospital.
Every tenant-owned model carries an `organization` column (directly or via `Location.organization`).

- **App level**: compose `OrganizationScopedQuerysetMixin` / `LocationScopedQuerysetMixin`
  (`core/common/scoping.py`) into **every** viewset over tenant data. "Did I compose the
  scoping mixin" is a mandatory review item — a miss is a cross-hospital PHI leak.
- **DB level**: Postgres RLS on every tenant table, fail-closed (unset session var = zero rows).
  **Enforced in production** (since 1 Sep 2026): `DATABASE_URL` = restricted `momcare_app`
  role (NOBYPASSRLS, no DDL); `MIGRATION_DATABASE_URL` for `migrate`/`createcachetable`
  (switched by command-name detection in `config/settings/production.py`, not the Procfile).
  Local/test use one `BYPASSRLS` role, so RLS isn't exercised by normal runs — use
  `scripts/verify_rls.py`. `TenantAwareJWTAuthentication` (`core/common/jwt_auth.py`) resolves
  identity under RLS, and (Phase 1) refuses a suspended/rejected/inactive hospital on every request
  (401, cached `ORG_STATUS_CACHE_SECONDS`, cleared on `Organization.save()`); refresh refuses it too (403).
- `bypass_rls()` restores the previous `app.rls_bypass` on exit — `SET LOCAL` survives a released
  savepoint, so without the restore a bypass inside a request leaked to the rest of it (fixed Phase 1).
  Uniqueness probes that must see every hospital (email, phone, employee id) run in it and return a bool only.
- `Patient` has **both** `location__organization` (the scoping path) and a direct `organization`
  FK (for per-hospital national-ID uniqueness across branches). Do not "simplify" it away.
- Scope **before** lookup; cross-tenant reads return **404, never 403**.

### Scoping paths
```
Patient → location__organization (never user__organization)
Pregnancy / Reading / Alert / RiskAssessment → pregnancy__patient__location__organization
  (Pregnancy: patient__location__organization)
Staff → user__organization
SecondaryProvider, PatientJoinRequest, DeviceEvent, OrganizationDeactivationRequest → organization
Device → organization OR loaned_organization OR wearer's hospital (assigned_pregnancy) OR owner_ngo (Phase 10A;
  exactly one owner: organization XOR owner_ngo). Hospital views use `devices.hospital_devices()`
Notification → organization (= recipient's; NULL for her pre-enrolment rows) + ALWAYS recipient=request.user
EmailOutbox → organization (the alert's hospital); NotificationPreference, PushDevice (22 Dec 2026) → user only, NO RLS
EmergencyContact → organization (= patient's hospital; NULL = on her account before enrolment)
DeviceModel, DeviceModelValidation → none (platform band catalogue + its evidence, no RLS, like geo)
DeviceCalibrationCheck → organization (Phase 15; the measuring hospital; band values copied, never joined)
DataBound, DataBoundChange → organization (always set; + location XOR patient for narrower levels)
MonitoringSession, MonitoringNote, PatientStatus, PatientAnalytics → patient__organization
ClinicalTag, StatusLabel, NoteTemplate → organization XOR location__organization (exactly one set)
PatientConsent, PatientConsentEvent → organization (= patient's hospital; NULL before enrolment)
MediaAsset, DocumentExtraction → organization (NULL = her own pre-hospital upload: owner=her, bypass + owner filter only)
SymptomReport, MedicationSchedule/Dose/MissedFlag, ExerciseLog, AvailabilitySlot, Appointment,
  PatientInstruction → organization (Phase 8; copied from patient/location) ; PregnancyTip → none (platform content, no RLS)
LabReview, LabResult → organization
AuthSession → user only, NO RLS (not tenant data; every query filters user=request.user)
OrganizationDecision → organization (Phase 9; append-only, DB trigger)
PlatformAuditLog, TOTPDevice, MFARecoveryCode, AuthEvent (Phase 16) → PLATFORM-ONLY RLS (bypass only, no tenant clause)
NGO tenant (Phase 10A) — its OWN variable app.current_ngo_id, never app.current_org_id:
Ngo → id ; NgoDocument, NgoInfoRequest, NgoServiceArea → ngo ; User → organization OR ngo (one, CHECK)
BandLoan, BandEvent (append-only), NgoTask → ngo ; BandApplication → ngo OR organization (the applying hospital)
Phase 10B: Ambulance, CrewMember, EmergencyOffer, HealthCamp(+Coordinator), Programme, Beneficiary → ngo
EmergencyCase → organization OR owner_ngo OR (status='requested' AND an undeclined EmergencyOffer for the NGO)
EmergencyContact (her lat/lng, address, callback) → case's hospital OR an ACTIVE EmergencyAccessGrant of the NGO
EmergencyAccessGrant → ngo OR case's hospital ; EmergencyEvent (append-only) → via its case
CoordinationNote (append-only) → ngo OR organization (exactly those two tenants)
Notification → organization OR ngo (Phase 10B: NGO members' feed)
Phase 11: PatientTransfer → from_organization OR to_organization (exactly its two hospitals) ;
  PatientTransferEvent (append-only) → via its transfer ; TransferredPatientSnapshot, TransferSnapshotItem
  (append-only, the sender's frozen copy) → organization (= the sender)
Phase 12: ReportExport, PopulationInsight → organization (+ the views filter the one person each belongs to)
Phase 14: MealEntry, MealPhoto, HydrationEntry (water log, 11 Dec 2026) → organization (copied from her patient; enrolment
  required; moved on transfer) + her views ALWAYS patient__user
Phase 16: ModuleRegistry (feature switches) → organization ; AIUsageEvent → organization (NULL = platform-side call,
  bypass only) ; ClinicalVisit → organization (copied from her patient; moved on transfer) ; app scoping
  pregnancy__patient__location__organization ; her views ALWAYS patient__user
Phase 17: ClinicalReminderAction → organization (copied from her patient; moved on transfer; append-only trigger
  except organization_id) ; ClinicalTask, ShiftHandover, HandoverItem → organization + branch reach in
  clinical_tasks/services.py (admin all; provider/nurse/care_manager their User.locations + assigned/written by them;
  drafts author-only) ; kept with the sender on transfer (her open tasks cancelled)
Phase 18: BirthRecord, Newborn → organization (copied from her patient; moved on transfer) ; MentalHealthScreening,
  ScreeningFollowUp → organization (append-only trigger except organization_id; moved on transfer, NEVER in the
  sender's snapshot) + views IsClinician only (never hospital_admin) + her views ALWAYS patient__user ;
  PatientPrintout → organization (kept with the sender) + her views ALWAYS patient__user AND requested_by=her
Phase 19: FetalMovementLog, ContractionSession → organization (copied from her patient; enrolment required; moved on
  transfer) + her views ALWAYS patient__user ; BirthPlan → organization (NULL = her draft before enrolment: user-keyed,
  bypass + user filter only, like EmergencyContact; moved on transfer) ; FamilyAccessGrant → user only, NO RLS (every
  query filters patient_user=request.user OR family_user=request.user; family payloads built under the bypass from the
  one woman an open grant names)
Phase 20: ContentVersion, WeeklyContent, Announcement → none (platform content, no RLS; the console writes) ;
  AnnouncementDismissal → user only, NO RLS ; SupportTicket, SupportMessage → organization OR ngo (the requester's
  tenant, exactly one; an internal note `is_internal` is hidden from every tenant session by the policy too) +
  views: tenant admins all of their tenant's, anyone else ALWAYS requester=request.user ; console in bypass
Phase 21 (NGO tenant): CommunityMember, CommunityConsent, CommunityConsentEvent (append-only), VisitChecklist,
  HomeVisit (immutable except one de-identification), ScreeningResult (append-only), Survey, SurveyResponse (append-only)
  → ngo ; CommunityReferral → ngo OR to_organization (exactly its two tenants) ; CommunityReferralEvent (append-only) →
  via its referral ; CommunityReferralLink (append-only) → organization ONLY (which patient she became: no NGO reads it,
  kept with the sender on transfer) ; her app reads her linked CommunityMember rows under the bypass + user filter
Phase 22 (NGO tenant): SupplyItem, StockMovement (append-only), CrewShift, TrainingRecord → ngo ; AmbulancePosition
  (UPDATE refused, DELETE bypass-only) → ngo AND a live EmergencyAccessGrant of its case, OR the case's organization
  while status dispatched/en_route/arrived (shared only while her location is) ; ScreeningResult context `camp` (+ camp;
  member NULL = a camp walk-in without consent, CHECK) ; NgoTask subject = exactly one of device, community_member,
  supply_item, training_record ; Location.latitude/longitude (hospital admin, the ETA's destination)
Phase 23: Subscription, Invoice, ImportJob → organization ; PlusGrant (26 Dec 2026) → PLATFORM-ONLY RLS (bypass only) ; Plan, RetentionSetting → none (platform numbers, no RLS) ;
  PlatformAdminIpRule → PLATFORM-ONLY RLS (bypass only)
Care messaging (21 Dec 2026): CareMessage → organization (her hospital when written; kept with the sender on transfer;
  append-only trigger except organization_id + the read/handled stamps) + her views ALWAYS patient__user ; staff reach
  in messaging/services.reachable_patients (admin all; provider/nurse/care_manager their branches + her care team +
  her message task's owner)
Phase 13: VitalReading, RiskAssessment, Alert, AlertEvent ALSO carry a database-derived organization_id: their RLS
  policy compares it directly (the app-level path above is unchanged) ; PatientDataExport, AccountClosureRequest
  → organization (her hospital at the request; NULL = never enrolled) + ALWAYS user filter on her side
```
An NGO session never sets the hospital variable, so **every hospital table reads zero rows for it** (the hard
data rule: no vitals, risk, obstetric history, notes, patient lists). NGO views compose
`NgoScopedQuerysetMixin` (`scope_to_ngo`, no unrestricted branch); cross-NGO = 404.
Only exception: `platform_admin`'s views are cross-tenant by design and run in `bypass_rls()`
(same sanctioned path as `escalate_alerts` and Django admin) — console views subclass
`PlatformConsoleView` (dispatch wrapped in `bypass_rls()`, gated `IsPlatformAdmin`).

## Roles — two-tier
- **Platform**: `platform_admin` (org null, bypasses scoping).
- **Hospital**: `hospital_admin`, `provider`, `nurse`, `care_manager`, `patient` (one `User.organization`).
- **App-only** (Phase 16, X4): `ngo_field_worker` (`User.ngo`, portal `ngo_field_app`; NOT in `NGO_ROLE_CODES`, so
  no NGO portal endpoint admits it -- tested over every `/api/ngo/` route; `IsNgoFieldStaff` / `NGO_TENANT_ROLE_CODES`
  = the NGO's people; Phase 21: invited by the NGO admin, invitation opens the app, uses only `/api/ngo/field/`;
  Phase 22: may be an ambulance's crew via `CrewMember.user` -- its app posts the fixes at `/api/ngo/field/ambulance/`) and
  `family_member` (no tenant, portal `family_app`; Phase 19: made by her family invitations, reads only through a
  grant -- `IsFamilyViewer` = family member or a patient following a relative, no superuser bypass).
  `core/users/portals.py::portal_for` maps every role explicitly; an unmapped role (or none) **fails closed**:
  login, MFA verify, verify-email and `/auth/me` answer 403 `role_not_supported`, no token.
- **NGO** (Phase 10A, D14): `ngo_admin`, `ngo_coordinator` (one `User.ngo`, `organization` null; `IsNgoMember` /
  `IsNgoAdmin`, no superuser bypass). Same login; `/auth/me/` and the login `user` carry `portal`
  (platform | hospital | ngo | patient_app) and, for NGO accounts only, `ngo_id`/`ngo_name`/`ngo_badge`.
- Use `settings.ROLE_*` constants matched against `User.role.code` — never hardcode role strings.

## Commands (everything via `uv`; default settings `config.settings.local`)
```bash
uv sync
uv run python manage.py migrate | createsuperuser | runserver
uv run pytest [--create-db]               # full suite, real Postgres (~3660 tests, 5 skipped)
uv run pytest momcare_platform/core -q    # faster core subset (~1550)
uv run ruff check . ; uv run ruff format .
uv run mypy momcare_platform
uv run lint-imports                       # import-linter contracts — run as standard verification
uv run python manage.py cleanup_media     # Phase 6: expired uploads + deleted documents' bytes (beat runs it hourly)
uv run python manage.py ocr_check [--download]  # Phase 6: run the configured OCR engine on a sample
uv run python manage.py check_heartbeats   # Phase 13: email MOMCARE_OPS_ALERT_EMAIL if escalation stopped (exit 1)
uv run python manage.py prune_notifications [--days 180] [--dry-run]   # Phase 13: read notifications only
uv run python manage.py partition_plan [--ddl TABLE]   # Phase 13: sizes, blockers, cut-over SQL (never runs it)
uv run python manage.py replay_band_recording FILE [--json]   # Phase 15: window rule on a raw recording (no DB)
uv run python manage.py prune_auth_events [--days 90] [--dry-run]   # Phase 16: sign-in events past retention
uv run python manage.py prune_ambulance_positions [--days 30] [--dry-run]   # Phase 22: finished cases' GPS fixes (first/last kept)
uv run python manage.py spectacular --validate --fail-on-warn --file /tmp/schema.yml   # must stay at 0 warnings
uv run pre-commit run --all-files
```
URLs: `/admin/`, `/api/` (and its alias `/api/v1/`, Phase 13), `/api/docs/` (Swagger, admin login), `/health/` (also `/`).

## Architecture
- `momcare_platform/core/` — `common` (no models: base classes, permissions, scoping, gating,
  middleware, validators), `geo` (countries/admin areas reference data, Phase 1), `users`, `organization`, `locations`, `staff`, `patients`, `notifications` (Phase 7: per-person `Notification` — table still `organization_notification` —, `EmailOutbox`, `NotificationPreference`, the `channels.notify()` seam), `monitoring`
  (app_label **`clinical_notes`**), `analytics`, `ai` (OpenRouter client, patient AI summary,
  summary templates, provider config; default model `google/gemini-2.5-flash-lite`; `gemini-2.5-flash` is retired on OpenRouter), `platform_admin`
  (Phase 9 super-admin console: `PlatformAuditLog`, `services.py`, `/api/platform-admin/{overview,applications,
  hospitals,organizations,deactivation-requests,activity,users,system-health,settings}/` + AI config + device
  models; see `docs/design/2026-12-01-phase-9-super-admin-design.md`). Platform admins are created with
  `createsuperuser` / Django admin only — no API. `ngo` (Phase 10A: the NGO tenant — `Ngo` = application +
  tenant, documents, info requests, service areas, members; review rules `ngo/review.py`; public
  `/api/ngo-applications/`, console `/api/platform-admin/ngos/…`, portal `/api/ngo/{profile,members,
  service-areas}/`; `docs/design/2026-12-01-phase-10a-ngo-portal-design.md`). Phase 20: `content` (ContentVersion,
  `registry.py` of overridable kinds — modules register theirs in `ready()` —, `services.resolve/resolve_all`, console
  `/api/platform-admin/content/…`; the email wording catalogue is `common/email_templates.py`) and `support`
  (Announcement, AnnouncementDismissal, SupportTicket, SupportMessage, `phi.py` screen). Phase 23: `billing` (Plan,
  Subscription, Invoice; `usage.py` derived counters, `payments.py` interface only), `bulk_import` (ImportJob, CSV
  onboarding through the single endpoints' serializers/services); `platform_admin/{dashboards,ip_rules,compliance}.py`;
  `common/retention.py` (the retention catalogue), `common/csvsafe.py` (`safe_cell`, one CSV-injection rule).
- `momcare_platform/modules/pregnancy/` — `vitals` (Device, VitalReading, RiskAssessment;
  app_label **`monitoring`**, unchanged so table names/RLS didn't move) and `alerts`
  (Alert, AlertEvent; label `alerts`) and `care_plans` (weekly AI nutrition/exercise plan,
  medications and notes; sweep via `run_ai_sweeps`) and `labs` (Phase 6: LabReview, LabResult).
  Phase 8: `symptoms`, `adherence` (schedules, doses, missed flag, exercise logs), `appointments`,
  `guidance` (instructions, tips), `home` (no models: `GET /api/my-home/`); Phase 13: `privacy` (her data export, account closure); Phase 14: `nutrition` (food log, score); shared view bases in
  `modules/pregnancy/shared.py` (`StaffScopedView`, `HerView`).
  Phase 12: `reports` (executive report, WHO ANC indicators, exports, population insight).
  Phase 16: `visits` (ClinicalVisit, IOM weight gain; Phase 17 `schedule.py`, the WHO 8-contact schedule).
  Phase 17: `reminders` (clinical reminders), `clinical_tasks` (task inbox, SBAR handovers).
  Phase 18: `delivery` (BirthRecord, Newborn, WHO postnatal schedule, `end_episode()`), `mental_health` (EPDS/PHQ-9
  instruments, screenings, follow-ups); `reports/printouts.py` (antenatal card, discharge summary PDFs).
  Phase 19: `companion` (FetalMovementLog, ContractionSession, BirthPlan; sourced text in `guidance.py`), `family`
  (FamilyAccessGrant, its token, payloads, emails); `appointments/video.py` (teleconsult provider interface).
  Phase 21: `community` (NGO field work: register, NGO-side consent, checklists, home visits, screenings, field sync in
  `sync.py`, referrals in `referrals.py`); `outreach/surveys.py` (feedback surveys).
  Phase 22: `supplies` (SupplyItem, StockMovement ledger); `community/camps.py` (camp screening); `emergencies/routing.py`
  (ETA provider interface), `tracking.py` (positions, ETA, prune), `rota.py` (shifts, training); `outreach/impact.py`.
  Phase 20: `guidance` gains WeeklyContent (`weekly_seed.py`) and `content.py` (tip + weekly kinds); `symptoms/content.py`
  (danger-sign wording kind).
- `core/media` (Phase 6, label `media`): MediaAsset, DocumentExtraction, upload checks, signed
  links, the OCR engine interface and the field parsers (`ocr/parsers.py`).
- `momcare_model/` — separate top-level, **framework-free** package (no django / momcare_platform
  imports): `predict.py::predict()` (XGBoost, Low/Medium/High, 88.4% test acc, returns `None`
  only if all 9 features missing), `clinical_categories.py` (display-only), `config.py`
  (`FEATURE_COLS` order matters, `ACTIVE_MODEL_VERSION="v1"`), artifacts in `models/artifacts/v1/`.
  `train.py`/`evaluate.py` are dev-only (`ml-train` group). `safety_net.py` (Phase 3) is the
  guideline safety net beside the model — pure, cited table (`PLATFORM_RULES`/`SOURCES`), served by
  `GET /api/meta/safety-thresholds/`; `flag_rate.py` + `manage.py safety_net_flag_rate --csv` measure it.
- Dependency direction **`modules → core`** only (import-linter). `core` must not import
  `modules`: use `django.apps.apps.get_model("monitoring", "RiskAssessment")` / `importlib`
  for runtime lookups. Routes are mounted explicitly in `config/api_router.py`; the
  `ProgramSpec` registry exists but is unused by choice.
- Shared bases (`core/common/models.py`): `UUIDPrimaryKeyModel` (all PKs are UUID — API ids
  are UUID **strings**), `TimeStampedModel`, `AddressMixin`, `Deactivatable` (**records are
  never physically deleted**).
- `ModuleRegistry` has an `organization` FK (per-hospital activation) but gating/seeding is
  deliberately not built (one module, always on).

## Key rules (each has full reasoning in the reference)
- **Login is email + password only.** Never re-add phone/username/identifier login (built,
  proven broken — 1 of 8 phone formats worked — reverted 15 Sep 2026). Phone is still collected
  as contact info: **convert blank → `NULL`** (`User.phone` is unique; `""` twice = IntegrityError).
- **Sessions & mobile tokens** (Phase 4, `docs/design/2026-12-01-phase-4-mobile-auth-design.md`):
  `X-Client-Type: mobile` puts the refresh token in the body (login, verify-email, refresh,
  logout) instead of the cookie, 30-day life; it never changes permissions. **The web cookie
  flow must stay exactly as it is** (live portal). Every login is an `AuthSession` (= refresh-token
  family, `sid` claim in every token; `core/users/sessions.py`); a refresh token that is not the
  family's `current_jti` is a **replay and revokes the session** (RFC 9700 §4.14.2). Access tokens
  of a revoked session are refused per request (`TenantAwareJWTAuthentication`). Password
  change/reset revokes every session. Mint tokens only through `sessions.start_session/rotate`.
- **Consents (D22)**: `PatientConsent` (current answer per purpose) + append-only
  `PatientConsentEvent`; keyed on her `user` and/or `patient`; pre-enrolment rows (org NULL) are
  linked to her hospital by `onboard_from_join_request`. Any feature that shares her data
  (family alerts, NGO band programme, emergency location, documents) must check
  `core/patients/consents.py::has_consent(user_or_patient, purpose)` first — never-asked = no.
  `Patient.consent_date` stays the general enrolment consent. Text versions (Phase 20) = `MOMCARE_CONSENT_TEXT_VERSIONS`
  (wording in the apps) + consent texts published through the content console (wording on the server, public
  `GET /api/meta/consent-texts/`); the last is current.
- **App-only accounts' emails open the app** (Phase 16: `core/common/links.py::opens_app` = patient, family_member,
  ngo_field_worker; Phase 19 family invitations too); reset and email-verification links use
  `MOMCARE_MOBILE_APP_LINK_BASE` (`core/common/links.py`); staff emails/invites keep `FRONTEND_URL`.
- **Staff are invited, never given a password by an admin** (passwordless account,
  `requires_password_reset=True`, emailed one-time link). Keeps alert acknowledgement provable. So (12 Dec 2026) an
  activated account's email is not editable by an admin (change-then-reset = choosing their password); deactivating
  staff ends their sessions and sign-in refuses a deactivated `Staff` row (`auth.staff_deactivated`); only a hospital
  admin manages a hospital admin; only a never-accepted invitation may be hard-deleted (SET_NULL accountability).
- **Region is derived, never asked**: `core/common/regions.py::region_for_country(country_code)` —
  an ISO alpha-2 lookup since Phase 1 (`_BY_CODE` is derived from the name table `_BY_COUNTRY`;
  `region_for_country_name()` keeps the name lookup); do not add a region field. The hospital's **time zone** is derived the same way at registration
  (`core/common/time_zones.timezone_for_country`, IANA `zone.tab` from `tzdata`: a one-zone country only, else UTC for the admin). Unsupported
  country → `None`. Mapping is duplicated in the frontend (`hospital-onboarding/regions.ts`) — edit
  both; a test checks they agree (skipped when the frontend checkout is not beside this repo).
- **Input validation has one home** (Phase 1): `core/common/validators.py` mirrors the frontend's
  rules; serializers attach them with `ValidatedFieldsMixin.field_rules`, never hand-written copies;
  `GET /api/meta/validation-rules/` serves them. Vitals plausibility = `VITAL_LIMITS` (the frontend's
  table). Emails stored lowercase (P4). IntegrityError → 409 via the exception handler.
- **Addresses are structured** (D23, Phase 1): `AddressMixin` has `country_code` (ISO alpha-2, the
  truth) + `admin1`/`admin2` (FK `geo.AdminArea`); `country` is the display name kept in step by
  `AddressMixin.save()`. Write serializers compose `geo/addresses.py::StructuredAddressMixin`
  (accepts a code or an exact name). Reference data in `core/geo` (no RLS); pickers at
  `/api/meta/countries/`, `/api/meta/admin-areas/`; GeoNames via `manage.py load_admin_areas`.
- **MRN is unique per hospital** (`unique_mrn_per_organization`), not platform-wide (Phase 1).
- **Private files** (`DatabaseStorage`) are served only with a 15-minute signed link minted by
  `storage.url()` in a scoped response; no token → 401, bad/expired → 404.
- **Auth throttles apply** (Phase 1): views list `throttle_classes = AUTH_THROTTLES`
  (`core/common/throttling.py`) — `throttle_scope` alone does nothing. Login also has a per-email
  failed-attempt limit. Token refresh has its own `auth_refresh` scope (`REFRESH_THROTTLES`, 300/min per address), never the
  default anonymous 100/day: every page load refreshes, and a hospital shares one address. Login and the MFA code use `LOGIN_THROTTLES` (their scope only, no 100/day either; 12 Dec 2026); the per-email
  failure count is serialised per address (`LoginFailureLimiter.serialize`, an advisory lock) so parallel guesses all count.
  Every stored caller address goes through `core/common/net.client_ip` (X-Forwarded-For trusted only to `NUM_PROXIES`, a real
  address or NULL), never the raw header. Sign-in stamps `User.last_login`
  (`auth._record_last_login`, under the bypass; the console and NGO team list show it; it also changes Django's one-time
  link tokens, so a sign-in ends any reset link issued before it). Staff/secondary-provider routes are hospital-staff only (patient → 404).
  Staff invitations use their own 72 h token (`core/users/tokens.py`); `email_sent` in responses.
- **No PHI in logs**: request logs print the path only (middleware, gunicorn `%(U)s`, Sentry
  `before_send`). Since 24 Dec 2026 also for loggers that are not ours: outbound URLs are not logged (`httpx`,
  `httpcore` at WARNING in `LOGGING`: FatSecret's query string holds her search words, OSRM's path her coordinates);
  the JSON formatter (`core/common/request_logging.py`) prints a `request` extra as `method` + `path` only (Django's
  loggers pass the request object, whose text form has the query string), cuts a `path` field at `?`, and removes what
  a Postgres error quotes below its first line (`DETAIL` = row values; `LINE n:` = the statement with its parameters as
  literals; `HINT`, `QUERY`, `CONTEXT`) from the message, the traceback and extras that are text, exceptions, dicts or
  lists (Celery's `data`). No email log line names the subject (`email_backends.py`, `mail.py`: two family subjects
  hold her first name; the masked recipient, the status and Resend's own refusal text only). That covers log records only. Not covered: a value in an error's first line; an error Python
  prints itself (a crash at start, the release-phase `migrate`). gunicorn's own error log ("Error handling request GET
  <address>" when a request times out or fails outside Django, "Invalid request from ip=...") is cut to the path by the
  `PathOnly` filter in `gunicorn.conf.py`; the traceback under it is not touched (`docs/HANDOFF.md` §5).
  Audit rows are written in their own transaction inside the tenant context.
- **Gestational age has one home**: `core/common/obstetrics.py::calculate_gestational_age()`,
  derived from EDD on read, never stored, never recomputed elsewhere. `gestational_age_long_display`
  (4-week "months") is additive, display-only.
- **Care team (`provider`/`nurse`/`care_manager`) lives on `Pregnancy`, not `Patient`** —
  pregnancy is a bounded episode; alert-escalation accountability must not be rewritten
  retroactively. Patient list embeds a flattened read-only copy.
- **`Pregnancy` is the enrol→discharge episode**; no separate enrolment table. `Patient.user`
  is optional. Self-registration = `PatientJoinRequest`.
- **Patient profile and join request** (7 Oct 2026, `docs/design/2026-10-07-patient-profile-and-join-request-design.md`):
  she fills in `GET/PATCH /api/my-profile/` once (identity only — never medical history, allergies
  or pregnancy dating; those are the clinician's). Name/phone/DOB/address live on `User`; only the
  rest is `PatientProfile` (no RLS: not tenant data). `POST /api/my-requests/` takes just
  `{organization, location?}`, refuses an incomplete profile, and freezes a server-built snapshot
  in `draft`. **There is no approve endpoint**: staff open `GET /api/patient-requests/{id}/` in the
  normal onboarding form and `POST /api/patients/` with `join_request` — that save is the
  approval (`onboard_from_join_request`, one transaction; sets `User.organization`). She lands in
  the requested branch, else the hospital default. Patients have **no gender field** (women only;
  `User.gender` stays for staff). The identity-document field is `national_id`, never `cnic`.
  Her care plan is **read-only** (`current-care-plan/` + `nutrition|exercise|medications|notes`,
  `/my-care-plans/`); she can never write to it. Replies to notes were once rejected on purpose
  (nobody watched that channel); since 21 Dec 2026 she writes to her care team only through **care messaging** (bullet
  below: owned, 24 h target, danger words flagged) — urgency still goes through readings, danger signs and SOS.
  Her readings/risk are read-only too: `pregnancies/{id}/my-readings|my-readings/latest|my-vitals-summary|my-risk`
  (patient serializers hide the device id and every staff review field; staff review filters are
  ignored for her). **A patient can never type or edit a reading** (manual entry is hospital-side);
  her phone may only *forward band windows* (D4, `source=device`, below), and
  **the AI summary is staff-only**. `my-risk` adds a plain `reason` sentence; rule data stays staff-side.
- **Onboarding (Phase 3, D20)**: `POST /api/patients/` requires `date_of_birth`, and
  `first_visit_labs` {hemoglobin, blood_glucose, glucose_context, measured_at?} whenever a pregnancy
  is opened — stored as that pregnancy's first `VitalReading` (the first carried-forward values).
- **Risk scoring = model plus safety net** (Phase 3, `docs/design/2026-12-01-phase-3-safety-net-design.md`).
  `reassess_risk(pregnancy, reading)` scores **the reading just saved** (signal passes it; a backdated
  reading gets its own row) and writes **one `RiskAssessment` per reading, unconditionally** (27 Sep
  rule, kept by D17), then `sync_alert_for()` in the same transaction. Model: age from her **DOB**
  (reading's `age` only if no DOB, recorded in `inputs_used`), Hb/glucose **carried forward** (Hb until
  the next test; glucose 7 days, a value < 70 only 24 h). Africa+Medium → High gives `model_level`
  (`risk_level` keeps the raw answer). Net: `momcare_model.safety_net.evaluate()` against effective
  **data bounds** (patient → location → organization → platform table; custom normal ranges must sit
  inside the platform severe lines; Medium/High derived). `final_risk_level` = max(model, net);
  `final_source` model/safety_net/both; also `safety_net_reasons`, `bounds_snapshot`, `completeness`,
  `missing_metrics`, `level_changed`. Confidence below the threshold → `flagged_for_review`, never
  changes the final level. A missing value never reads as Low. **Since 21 Dec 2026** (design doc
  "Revision, 21 Dec 2026"): Hb > 16.0 and diastolic ≤ 56 are Medium, 38.0 °C is High; a NULL custom
  side takes the platform line, and a side with no severe line can only be narrowed; the five labels take
  the net's lines (a label never reads "Normal" over a raised vital; glucose is Low/Normal/High by timing; **every
  payload shows `RiskAssessment.current_categories()`, never the stored `*_category` columns** -- rows scored before that day
  still say "Normal" for a glucose of 30, 26 Dec 2026);
  `predict()` returns None without a measured vital (age alone is not one) and an input outside the
  training range → `flagged_for_review` + `inputs_used.model_out_of_range`. Known, not fixed: with the
  band's stress/activity scores present the v1 model ignores Hb (the net catches it). `current_risk()` = latest by
  `reading__recorded_at`. Her latest *reading* (summary, snapshot, lists, carry-forward) orders by
  `core/common/ordering.NEWEST_FIRST` = recorded_at then created_at: two lab reports collected the same day are both
  stamped 09:00 (10 Dec 2026: without it the older report's values were shown as her latest). Thresholds/sources: never edit without the design doc's source table.
- **Band data (Phase 5, `docs/design/2026-12-01-phase-5-device-ingestion-design.md`)**:
  `/api/my-device/` (+ `pair|unpair|status|windows`) resolves through HER active pregnancy
  (enrolment required, D18; no ids in the URLs). Pairing needs a band her hospital registered;
  one band per pregnancy; uploads need `Device.paired_at`. `POST my-device/windows/` = up to 12
  five-minute windows (gzip ok, 1 MB cap): per-second vitals are plausibility-filtered
  (`VITAL_LIMITS`), **median if ≥150 of 300 usable else empty** (`ingestion.py`); temperature
  arrives °C, stored °F; BP = last valid pair; one `VitalReading(source=device, window_start/end,
  sample_counts, window_quality, unverified_device)` per window, **idempotent on (device,
  window_start)** (DB constraint), each scored by the normal signal; an `empty` window is stored
  but never scored. Windows starting before `assigned_at` (a previous wearer; review batch 57) or in the future are
  rejected per window. `DeviceModel` catalogue (`/api/platform-admin/device-models/`): a band
  whose model is missing/retired/unvalidated still pairs, readings flagged `unverified_device`.
  Notices (`DeviceEvent`, low battery < 20%, no data > 4 h via `check_device_offline` beat/cron)
  stay the condition (`my-device` `notices`); opening one also notifies her (and, offline, her care team). Owner = `Device.organization` or (Phase 10A) `Device.owner_ngo`.
- **Documents and OCR (Phase 6, `docs/design/2026-12-01-phase-6-documents-ocr-design.md`)**:
  uploads are checked on the bytes (`media/validation.py`: JPEG/PNG/WebP/PDF magic bytes, images
  ≤10 MB, PDFs ≤10 pages, EXIF stripped) and stored under random keys (`MOMCARE_MEDIA_STORAGE`:
  bucket / Postgres / `private_media/` — never `MEDIA_ROOT`). Files leave **only** through a
  5-minute signed link (`media/links.py`, `/media/documents/<id>/?token=`) minted after a scope
  check; mint and download are audited. Storing her document needs `document_storage` consent
  (409 `consent_required`). OCR = `enqueue()` → task `ocr.run_extraction` on queue **`ocr`** (own
  worker, easyocr in the optional `ocr` dependency group — never in the main deps); 202 + poll.
  Engines: `EasyOCREngine` (lazy import) / `FakeOCREngine` (tests, dev; `engine: "fake"`).
  **Nothing OCR-derived is saved without a human Save/Verify**: pre-fill uploads are unattached
  until the onboarding Save (`documents`, `document_storage_consent`) or `PATCH my-profile`
  (`id_document`) attaches them (consent) or deletes them (no consent); unsaved ones expire in 24 h
  (`cleanup_media`, beat `media.cleanup`). Lab reports: her `POST /api/my-documents/` (enrolled +
  consent) → `LabReview`; clinician `verify` → `LabResult` rows + one
  `VitalReading(source=lab_report, recorded_at=collection date)` for Hb/glucose AND the vital signs the report
  prints (9 Dec 2026: blood pressure, heart rate, respiratory rate, temperature, SpO2; scored by the normal signal,
  carried forward); `reject` needs a reason she reads. The manual reading endpoint
  never accepts `source=lab_report`. Real-document OCR accuracy is **unmeasured** (99% only on
  synthetic printed documents). Lab parser rules (`ocr/parsers.py`): a row is read only if it STARTS with a known test name;
  "Hemoglobin A1c" / "Hb A1c" / "Hgb A1c" are HbA1c, never a haemoglobin count (`_resolve_a1c`; it once came out as
  Hb 6.2 g/dL, a severe-anaemia reading nobody measured); a test name of 7+ letters that matches only once look-alike letters
  are treated as equal (i/l/1, o/0: "Hemogiobin") is read but ALWAYS flagged `needs_attention` with the printed label in
  `note` (`match_analyte_loosely`; short names such as Hb, Plt, TSH are never matched loosely).
  A glucose timing printed after a generic name ("Blood Glucose (Random)", "Blood Sugar - Fasting", "(R)"/"(F)" in
  brackets only) files it as random/fasting (`_resolve_glucose_timing`). Under a "Reference Range" header, a range
  EasyOCR read as two cells with its dash lost ("70", "140") is read when there are exactly two numbers, low before
  high (`range_column`, `_split_range`); without the header two loose numbers are never a range (10 Dec 2026).
  A count unit is read with its exponent misread ("X1OA9/L": o for 0, a/e for ^; whole unit only, 10^3/10^9 per L/uL,
  `_COUNT_LOOKALIKE`) and without its x ("245 10^9/L" is the unit, not the range's start).
  **Report vitals (9 Dec 2026, `docs/design/2026-12-09-lab-report-vitals-extraction-plan.md`)**: analytes `systolic_bp`,
  `diastolic_bp`, `heart_rate`, `respiratory_rate`, `temperature` (stored °F; °C converted, an unlabelled 30-45 is read as °C
  and flagged), `spo2`, mapped to the reading by `labs/services.READING_FIELD` -- never a second reading path, nothing is
  stored before the clinician's Verify, plausibility = `VITAL_LIMITS`. Blood pressure is read ONLY as a `120/80` pair
  (`_blood_pressure`, a lost slash such as `13035` is left unread, never guessed) and Verify needs both numbers with the
  systolic above the diastolic (400 `results`). A label that only starts like a vital (pulse pressure, heart rate
  variability, pulse oximetry, RR interval, the baby's heart rate) is not one (`_NOT_HER_VITAL`). A unit printed in the
  label's brackets (`Hemoglobin (g/dl)`) is the unit. **A report with a header naming moments (Admission / Discharge,
  Current / Previous...) keeps the LATEST printed value per row** (`moment_columns`, rank then right-most) and quotes the
  others in the row's `note`; two values read as one cell are flagged. **A report reading older than a newer reading of
  hers is scored and kept but raises or sharpens no alert** (`alerts.services.is_superseded_report_reading`, Verify says so
  in `reading_note`): before this an old report with a severe BP raised a High alert and emailed family beside her normal
  reading from today. Real-photo accuracy of the vitals/column reading is **unmeasured** (synthetic OCR-shaped text only).
  **Report checks (10 Dec 2026, `docs/design/2026-12-10-lab-report-checks.md`)**: both lab uploads refuse an unclear
  photo at once (`core/media/quality.py`: too small/dark/blank/blurry, 400 `photo_*`, nothing stored; PDFs unchecked);
  after OCR `labs/checks.py::apply_checks` (worker: `core.media.signals.extraction_finished`; inline: `open_review`)
  closes the review as `rejected` with `auto_check` = unreadable | no_results | name_mismatch (a name read with
  confidence sharing NO word with hers; one shared word passes, a married name included; an unclear or missing name is
  only `name_check` for the clinician) and asks the uploader for a new one. A check only refuses, never stores; an OCR
  failure that is not the photo's fault never closes a review. Her care team is notified only once her upload passes.
  Photo thresholds are settings, calibrated on synthetic pages only.
- **Notifications and alert email (Phase 7, `docs/design/2026-12-01-phase-7-notifications-design.md`)**:
  every producer calls `core/notifications/channels.notify()` (in_app always; email; push since 22 Dec 2026, below;
  SMS an unregistered stub). Feeds are per person (`/api/notifications/`, her `/api/my-notifications/` -- she may DELETE one of her own notices (11 Dec
  2026, her row only; the alert itself stays);
  `/api/organization/me/notifications/` = alias for the live portal). Alert emails returned only
  with the P1 safeguards (commit `da94b70` removed the unguarded ones — shared Resend quota):
  `MOMCARE_ALERT_EMAILS_ENABLED` (**off in production by default**; the live deployment sets it on), every email to
  `MOMCARE_TEST_INBOX` when set (outside production a real backend without one sends no alert
  email), one email per alert per recipient, plus one critical (High) email if the alert worsened after a non-critical one (`EmailOutbox.dedupe_key`, `:critical` suffix, + partial unique index; review batch 44),
  every decision an outbox row shown as the alert's `email_deliveries`. Critical = High (cannot be
  muted); non-critical = a Medium alert's escalation. Family: one email per High alert, only with
  `family_alerts` consent, agreed text only (first name, plain-word reason, doctor's phone, one-time
  24 h "I am with her" link → `/api/public/acknowledge-presence/`, GET looks, POST uses once →
  `AlertEvent family_present`). Email bodies live only in `alerts/notifications.py` and are tested
  for PHI. Low-confidence flags still send no email.
- **Emergency contacts (Phase 7)**: `EmergencyContact` rows (several, one primary, last one cannot be
  removed, soft delete) on her record, or on her account before enrolment (moved at enrolment).
  The `emergency_contact_*` columns on Patient/PatientProfile are a deprecated **mirror of the
  primary** — only `patients/emergency_contacts.py` writes either. Onboarding requires one only
  under `MOMCARE_STRICT_ONBOARDING`. Her alert history: `GET /api/my-alerts/` (plain words only).
- **Clinical workflows (Phase 8, `docs/design/2026-12-01-phase-8-clinical-workflows-design.md`)**:
  danger-sign catalogue in code (`symptoms/catalogue.py`, WHO PCPNC C15/C7, en+ur, emergency/urgent);
  `POST /api/my-symptoms/` (enrolment required) stores her signs + note + latest-reading snapshot and
  raises a **symptom-source alert** via `alerts.services.raise_source_alert()` (emergency → High,
  urgent → Medium; folds into the one live symptom alert, `reason_text` names the sign; closed only by a
  clinician; her app's optional `client_id` replays the stored report, `services.file_report`, 11 Dec). **Symptoms never write a RiskAssessment (D19).** Medicines: `MedicationSchedule` on a
  `CarePlanMedication` (provider-only PUT), doses generated lazily, she confirms today/yesterday only;
  3 days in a row with a dose not taken → `MedicationMissedFlag` (once per streak, cleared by a taken
  dose). Her `GET /api/my-medicines/schedules/` (24 Dec 2026, read-only, enrolment required like her doses) lists her running
  schedules (active, medicine active, end_date null or >= her today) with `time_zone` (her location's zone, the doses' zone)
  and `today`, so her app sets local reminders; never staff fields. Appointments: capacity-1 slots, no double booking (row lock + partial unique index), reschedule
  = old `rescheduled` + new booked with `rescheduled_from`; reminders 24 h before (beat/command, email via
  the P1 outbox, `audience=patient`). Weekly opening (21 Dec 2026): `POST /api/availability-slots/bulk/` (days_of_week,
  HH:MM wall-clock in the location's zone, slot_minutes, ≤ 56 days, ≤ 500 slots, `preview`) runs the single create's
  rules (`services.slot_time_problem`, staff lock, same overlap rule) and skips+counts past/overlapping slots. Instructions are **one-way** (clinician writes; no reply endpoint,
  on purpose; her questions go through care messaging, 21 Dec 2026). `clinical_baseline` (MC-004: DOB, EDD, gravida, blood group, Hb + glucose this pregnancy)
  is on her home and on `GET /api/patients/{id}/`. Tips are sourced platform content (`guidance/tips_seed.py`).
- **Alert escalation** climbs only when the sweep runs: the beat task `alerts.escalate_due_alerts` (every minute,
  under `bypass_rls()`; production's only clock) or `manage.py escalate_alerts` (the old Railway cron: no schedule any more);
  both write the escalation heartbeat `/health/` reports. Idempotent, tier computed from the clock.
  `AlertEvent` is append-only (Phase 3: events carry `reading` + `rule`). `Alert.source` =
  vitals/symptom/lab/sos/mental_health (Phase 18), one live alert per pregnancy **per source**; only vitals alerts follow
  scoring. **Steady alerts (D17)**: a vitals alert closes "recovered" only after 30 min AND 6+ Low
  readings after its newest abnormal reading (`last_trigger_recorded_at`); an older reading never
  closes it. A carried value a clinician already handled does not re-raise. Resolving by a clinician
  starts a **48-hour watch** (`Pregnancy.watch_until`): any measured net breach → High, tiers 1+2 told.
- **Background jobs (Phase 2)**: start slow work only through `core/common/tasks.py::enqueue()`,
  never `task.delay()`. No broker (`REDIS_URL` unset or `memory://`: local, CI, tests) = runs inline, as before; a real
  `redis://` (production: Redis, `worker`, `beat` and `ocr-worker` on Railway) = sent after commit to queue `default`
  (escalation, heartbeat, token flush), `ai` (summaries, care plans + reading advice, AI sweeps) or
  `email` (every email). A worker has no tenant: tasks load by id under `bypass_rls()`. Emails
  return `EmailOutcome` sent/queued/failed (truthy unless failed); staff invite/resend responses
  add `email_status`. **AI summary on a reading is debounced** (only if the final risk level changed
  or the summary is >24 h old) and coalesced per patient with a broker — this re-narrows the 27 Sep
  "every reading" rule on purpose (roadmap Phase 2); a **verified lab report** always refreshes it (10 Dec 2026,
  `ai.services._from_verified_report`: rare, clinician-signed, else the summary quoted the older value as her latest).
  RiskAssessment `post_save` hooks (AI, care plan)
  fire on **create only**; a review save triggers nothing. Beat schedule is in `CELERY_BEAT_SCHEDULE`
  (code, file scheduler). The file is lost on every deploy, so an interval restarts from beat's start: the four
  daily jobs (token flush, the three prunes) are `crontab` entries at 21:10, 21:20, 21:30, 21:40 UTC, never a
  24-hour interval (tested). Gunicorn options live in `gunicorn.conf.py` (path-only access log).
  Production `NUM_PROXIES` defaults to 1. Patient search uses the `patient_search_trgm` trigram
  index (`PATIENT_SEARCH_FULL_NAME` must match it).
- **Risk review workflow**: `review_status` = pending/reviewed/escalated; `review`/`escalate`
  (label only, no Alert side effect)/`bulk-review` require `confirmed_risk_level`; gated
  `IsClinician | IsHospitalAdmin`. Needs `needs_attention` (actionable OR flagged) + pending.
  The queues (`risk_review`/`low_confidence`, KPI counts) list only rows with `level_changed`.
  Alert acknowledge/resolve stays `IsClinician`-only. Patient deactivate/reactivate =
  `IsHospitalAdmin | IsCareManager`.
- **Data bounds** (`modules/pregnancy/vitals/bounds.py`, `api/bound_views.py`): `GET /api/data-bounds/`
  (`?patient=`/`?location=`; effective bounds + `source_level`/`is_custom`), `PUT /api/data-bounds/
  organization/` (hospital_admin), `locations/{id}/` (hospital_admin or that location's manager),
  `patients/{id}/` (clinician or hospital_admin), `GET /api/data-bounds/history/` (append-only
  `DataBoundChange`). Both nulls = reset to inherited. Platform level is code only (P5).
  Readings also take `spo2`, `respiratory_rate`, `glucose_context` (temperature stays °F).
- **Workflows/Care Activities are query params on `GET /api/patients/`**, not standing
  endpoints (consolidated 26–27 Sep 2026 — do not recreate the queue endpoints):
  `?workflow=risk_review|low_confidence|care_plan_review|care_plan_missing|lab_review`, `?care_activity=monitoring_follow_up|unseen_readings|reading_reminder|medication_missed|appointment_no_show`
  (Phase 17, `SWITCHABLE_CARE_ACTIVITIES`: `anc_contact_overdue|gdm_screen_due|aspirin_review_due|td_due|ifa_review_due`
  + Phase 18 `epds_screen_due|mental_health_follow_up|postnatal_contact_due` — feature off: 403 on the list, `null` count),
  plus `?location=`/`?is_active=`/`?care_manager=`/`?provider=`/`?nurse=`/`?assigned_to=me`.
  Combined counts: `GET /api/patients/dashboard-kpis/`; org-wide totals (always org-scoped,
  never location-narrowed): `GET /api/patients/quick-lookup-kpis/`. Condition functions live in
  `modules/pregnancy/vitals/services.py` / `labs/services.py` / `adherence/services.py` / `appointments/services.py`
  (resolved via `importlib`) and `core/analytics/services.py`.
  Care Activities are live stateless snapshots (no status/review). `unseen_readings` keys off
  `Patient.last_risk_change_at` (a reading whose level CHANGED), not every reading. **Rejected on
  purpose**: Out of Range, Priority Patients (CMS billing-cycle score).
- **Analytics**: `PatientAnalytics(patient, period_month, monitoring_seconds)`;
  `Patient.last_monitoring_contact_at`/`last_reading_at` are plain columns. Always a full
  recompute from source, never an incremental delta; signals live in the consumer app.
- **Clinical monitoring** (`core/monitoring`): `ClinicalTag`/`StatusLabel`/`NoteTemplate` are
  scoped org XOR location and copied down to new Locations via `post_save`; `MonitoringSession`/
  `MonitoringNote`/`PatientStatus` attach to `Patient` (+ optional `pregnancy`). Single
  programme — no RPM/CCM split, no billing.
- **Reading statistics / vitals summary / staff audit report**: plain arithmetic, no ML.
  BP & HR round to whole `int`; other vitals 1-decimal `float` (`round_metric_value()`).
  Audit report access reuses `can_manage_staff()`.
- **Admin must never allow** delete of organizations, patients, pregnancies, readings,
  assessments, alerts, documents or lab results; readings/assessments/lab results are not editable
  (a correction is a new reading / a new verified report).
- **Clinical thresholds are unreviewed by an obstetrician** (model data, category cutoffs,
  safety-net table and its builder's calls, escalation/recovery/watch timings). Required before real clinical use — never imply otherwise.
- **Hospital review rules (Phase 9) live in `organization/review.py`** — the frontend's table:
  pending→approved|rejected, approved→suspended, suspended→approved, **rejected is final** (re-apply).
  Reject/suspend need a reason. Console and Django admin both call `platform_admin.services.decide_hospital`;
  `set_review_status` is the low-level writer (stamp, note always replaced, default Location, one email + one
  `OrganizationDecision` per genuine change). Emails: approved, rejected, suspended, reactivated.
- **Console never returns clinical data** — organisation/account/decision data and bare counts only (tested by
  key absence). User governance (suspend, reactivate, force reset, revoke sessions) never sets a password and
  refuses your own / any platform-admin account. Every platform-admin action writes `PlatformAuditLog`.
- **Platform-admin TOTP (Phase 9)**: enrolled account → login returns `mfa_required` + `mfa_token`, finish at
  `/api/auth/mfa/verify/`; session gets `AuthSession.mfa_verified`. `MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED`
  (default **False**, production too — the live admin has no authenticator) makes `IsPlatformAdmin` demand it.
  Phase 23: enrolment also open (opt-in) to `hospital_admin` and `ngo_admin` (`CanEnrolMfa` = `mfa.ENROLMENT_ROLES`);
  the REQUIRED switch binds platform admins only; on/off is an `AuthEvent` (`mfa_enabled|disabled`) for everyone.
- **Licence scan**: `Organization.license_document` → `MediaAsset(category=hospital_licence)`; upload at
  registration (multipart `license_image`) or `/api/organization/me/license-image/`; signed links only.
- **NGO review (Phase 10A) lives in `ngo/review.py`** — the frontend's NGO_TRANSITIONS: pending→under_review
  →verified|rejected, verified↔suspended, rejected final. Reject/suspend need a reason; documents verified/rejected
  one by one only under review; **approval needs both required documents verified** and creates the NGO admin
  passwordless with an invite link (`/reset-password/ngo/<uid>/<token>`). Badge text **"Verified by MomCare"**,
  never "Government verified". One email per real change; every action in `PlatformAuditLog` (target `ngo`).
- **NGO band programme (Phase 10A, `modules/pregnancy/bands`)**: NGO bands are `Device(owner_ngo, ngo_status)`
  (in_stock → deployed → recall_pending → returned → in_stock | retired; `offline`/`low_battery` are live display
  states). The NGO sees battery and last sync only — **never a reading** (readings keep hospital-only RLS).
  Band applications (her app before enrolment, D18, or a hospital) need `ngo_band_programme` consent; her name,
  area and note are shown to the NGO only while it is granted. An allocated band pairs in `my-device/pair` only
  once she is enrolled (her open loan, looked up under a narrow bypass). `generate_ngo_tasks` (beat/cron) opens
  coordinator tasks. NGO payloads are built field by field (`bands/api/serializers.py`) and tested for clinical keys.
- **Emergencies (Phase 10B, `modules/pregnancy/emergencies`, D15/D18/D19/D22)**: triggers are her SOS
  (`/api/my-emergency/sos/`, allowed before enrolment; `location_sharing_acknowledged: true` is her consent **for
  that case only** — never flips her standing `emergency_location` consent; with a hospital pregnancy it also
  raises an SOS-source alert, never a risk change) and a hospital's request (`/api/emergencies/`; needs her
  `emergency_location` consent or staff confirmation). A top-tier live High alert only *suggests* it
  (`ambulance_suggested`); **nothing auto-dispatches**. Routing: an `EmergencyOffer` per verified NGO covering her
  district; **first accept wins via one conditional UPDATE** (`status='requested'`; `one_live_grant_per_case` is
  the DB backstop) — never replace it with read-then-write. Lifecycle requested→accepted→dispatched→en_route→
  arrived→handed_to_hospital→closed (+cancelled), strictly in order; `EmergencyEvent` append-only. **The NGO sees
  her location/callback only through an active `EmergencyAccessGrant`** (created on accept, revoked on
  close/cancel, capped by `MOMCARE_EMERGENCY_GRANT_MAX_HOURS`), checked in `ngo_case_payload` AND by the
  contact table's RLS; never her name or any patient/pregnancy/alert id. Ambulance "busy" is derived from open
  cases, never stored. `escalate_unaccepted_emergencies` (beat/cron) hands unaccepted requests to the hospital
  after `MOMCARE_EMERGENCY_ACCEPT_MINUTES` (10). Coordination notes: one case or one *hospital* band loan,
  exactly the NGO and the hospital, append-only. Design: `docs/design/2026-12-01-phase-10b-ngo-emergencies-design.md`.
- **Outreach (Phase 10B, `modules/pregnancy/outreach`)**: health camps (her app: `/api/health-camps/`, verified
  NGOs' upcoming camps only), programmes (admin writes), beneficiaries (from an approved band application; name/
  area/band shown only while `ngo_band_programme` consent is granted), reports `/api/ngo/reports/` + CSV export:
  **de-identified counts, 1-4 people shown as "<5", response times only over 5+ cases**. NGO settings
  (`/api/ngo/settings/`, `PATCH /api/ngo/profile/` contact fields only, admin), NGO notification feed
  `/api/ngo/notifications/` and `muted_in_app_types` (only `MUTABLE_IN_APP_TYPES`; emergencies never mutable).
- **Patient transfer (Phase 11, D24, `modules/pregnancy/transfers`, design
  `docs/design/2026-12-01-phase-11-patient-transfer-design.md`)**: sender's hospital_admin/care_manager requests
  (`POST /api/patient-transfers/`), receiver's accepts/declines, sender cancels while requested; one open transfer
  per patient (partial unique index). Before acceptance the receiver sees only `patient_summary` (frozen at the
  request: name, DOB, masked national ID, city) + reason + referral note, never her id or anything clinical.
  **Accept = one transaction under `bypass_rls()`** (`services.accept_transfer`, row-locked: concurrent decisions
  serialise, the loser gets 409): receiver national-ID/MRN uniqueness first (409, transfer stays requested,
  refusal recorded), sender's frozen copy, future sender appointments cancelled, sender's band (owned or lent to
  it) returned (an NGO band lent to her stays), care team cleared, Patient.location+organization moved (MRN =
  receiver's or NULL; secondary provider cleared), every table with its own `organization` column for her rows
  moved (`services._DENORMALISED`; **a test fails if a new such table is neither moved nor listed in
  `KEPT_WITH_SENDER`**), live alerts re-routed (`alerts.services.reroute_for_transfer`: open, tier 1,
  `Alert.ladder_started_at` restarts the clock — escalation reads `escalation_clock_start`), her User moves,
  she is notified; every step a `PatientTransferEvent` both sides see. Names of the other hospital/users are
  copied onto the transfer — never join across the boundary. **Her record can now hold entries by users the
  reading hospital cannot see**: author FKs that are NOT NULL must be prefetched, never `select_related`
  (an INNER JOIN drops the row under RLS), and read via `core/common/people.related_or_none()` in
  serializers. Sender history: `GET /api/transferred-patients/` (+ `{id}/`, `{id}/readings/`), location-scoped.
  Her app: `GET /api/my-hospital/`.
- **Reports (Phase 12, `modules/pregnancy/reports`, `docs/design/2026-12-01-phase-12-reports-design.md`)**:
  `GET /api/reports/executive/` and `/anc-indicators/` (`?from=&to=&location=`, ≤ 366 days) are computed on request
  with DB aggregates only (fixed query count, tested) — never a Python loop over a hospital's rows. Reach
  (`reports/scope.py`): hospital_admin = the hospital (`location` narrows), a location manager = only the branches
  they manage, others 403; every query names org + branches explicitly (the export worker runs under bypass).
  Transferred-out mothers are counted only from the sender's `TransferredPatientSnapshot`. ANC indicators: only the
  four honestly computable ones (first contact ≤ 12 weeks, BP in T3, Hb measured, anaemia at first Hb — Hb lines
  imported from `momcare_model.safety_net`), the rest listed `not_computable` with reasons. Exports
  (`POST /api/reports/exports/` → 202): `enqueue()` task `reports.build_export` (queue default), file =
  `MediaAsset(category=report_export)` via `media.services.store_generated`, 5-min signed link, expires after
  `MOMCARE_REPORT_EXPORT_HOURS` (cleanup_media), visible only to the requester, branch reach frozen;
  `patient_list` (PHI) is hospital_admin only; CSV cells are formula-escaped. Population insight (MC-041,
  `GET /api/reports/population-insight/`, clinicians): one per clinician per day, task `ai.population_insight`;
  **only aggregate counts go to OpenRouter** (tested), plain-statistics paragraph without AI.
- **Scale and operations (Phase 13, `docs/design/2026-12-01-phase-13-scale-ops-design.md`)**: the four hot tables'
  `organization_id` is written **only by the database** (`DerivedTenantForeignKey`, `db_returning`, no FK): a
  `BEFORE INSERT OR UPDATE` trigger overwrites it from the row's chain under the caller's RLS (a session that cannot
  see the pregnancy derives NULL → refused), and cascade triggers rewrite it when a patient's branch moves to another
  hospital or a pregnancy changes patient. **Never set or "fix" it in code**; the transfer only *checks* it
  (`DERIVED_BY_DATABASE`, 500 `not_moved` + rollback if a row still names the sender). Policies read settings through
  scalar subqueries (`(SELECT NULLIF(current_setting(...)))`, one evaluation per statement). Every connection runs
  `jit=off`. Live-safe migration pattern for a hot table: nullable column + trigger → non-atomic batched backfill
  (`core/common/online_schema.py`) → CHECK NOT VALID/VALIDATE → SET NOT NULL → `AddIndexConcurrently` → policy swap
  in its own atomic migration. **Partitioning: plan only** (`manage.py partition_plan [--ddl T] [--upkeep T]`,
  `core/common/partitioning.py`; readings/assessments are blocked by inbound FKs; the generated cut-over is tested on
  the audit log). `/api/v1/` = alias of `/api/` (second include, namespace `api-v1`; `reverse()` keeps `/api/`;
  audited like `/api/`; refresh cookie stays on `/api/auth`). OpenAPI: `core/common/schema.py` (`MomCareAutoSchema`,
  JWT extension, `/api/v1/` dropped); `manage.py spectacular --validate --fail-on-warn` must stay at **zero** (tested)
  — never name a view attribute `action` (it broke the whole schema). Data rights (`modules/pregnancy/privacy`): her
  `POST /api/my-data-export/` → 202 (JSON of what she sees in the app, `MediaAsset(category=data_export)` with no
  hospital and no patient, signed link, expires `MOMCARE_DATA_EXPORT_HOURS`); `POST /api/my-account/closure/`
  (`confirm: true`) → her hospital_admin decides (`/api/account-closures/…`), the console only for `organization IS
  NULL` (`/api/platform-admin/account-closures/…`); completing removes the login and minimises the **account**
  (deactivate, `end_all`, unusable password, e-mail replaced, identifiers cleared) and **retains the clinical record**;
  a pending request follows a transfer. Ops: `check_heartbeats` (cron / beat `common.check_heartbeats`) emails
  `MOMCARE_OPS_ALERT_EMAIL` via the outbox (`audience=ops`, org NULL, hourly cooldown as the dedupe key) when
  escalation is stale > 10 min or never ran; slow requests logged on `momcare_platform.slow_requests` (path only);
  Sentry options in `core/common/observability.py` (sentry-sdk **3.x**: no `send_default_pii`; scrubbing in
  `scrub_sentry_event`); `prune_notifications` deletes only **read** notifications older than 180 days — never audit,
  append-only, outbox or clinical rows. Load tests: `loadtests/scale_locustfile.py` + `manage.py seed_loadtest`
  (DEBUG) + `config/settings/loadtest.py`; EXPLAIN review: `scripts/explain_hot_queries.py`. Production database
  cache `MAX_ENTRIES` 100,000 (300 culled the heartbeat).
- **Nutrition daily log (Phase 14, `modules/pregnancy/nutrition`, `docs/design/2026-12-01-phase-14-nutrition-design.md`)**:
  her `/api/my-nutrition/` (`foods/?q=`, `foods/{provider}/{id}/`, `entries/` CRUD — **her today/yesterday only**,
  soft delete —, `score/`, `scores/`, `photos/` upload → `confirm`/`discard`/`file-link`); staff read
  `/api/pregnancies/{id}/nutrition-log|nutrition-score/`; `GET /api/meta/nutrition-requirements/`. Enrolment required
  (D18). **Nutrients are looked up by the server at log time** (never the app's numbers) and snapshotted on the entry;
  a typed food keeps every nutrient NULL. Food search = `foods.py` provider interface: the South Asian dish table first (`DishProvider`, `pk_dishes`: ~100 cooked dishes in `dish_table.py`, **generated from the Indian Nutrient Databank 2024 `INDB.xlsx` by `scripts/build_dish_table.py`, never edited by hand**; matched on dish phrases only — a bare ingredient (egg, milk, aloo) is not one; deep-fried recipes excluded (INDB counts all frying oil); a missing dish may map to a named nearest recipe, said in `description`; its matches lead, the chain below fills the list and keeps `provider`/`fallback_reason`; response adds `dish_source`, `translated_query`; licence to confirm with the INDB authors), then FatSecret (OAuth2 client
  credentials, `DJANGO_FATSECRET_CLIENT_ID/SECRET`, token cached, never logged/returned) → USDA FoodData Central
  (`UsdaFdcProvider`, only with `DJANGO_USDA_FDC_API_KEY` — **no DEMO_KEY fallback**; key in the `X-Api-Key` header,
  never a URL/log/response; generic data types only, nutrients by FDC nutrient id per 100 g with the unit checked;
  answers cached, a 429 pauses it 5 min) → the local table
  `food_table.py` — **generated from USDA SR28 ABBREV.txt by `scripts/build_food_table.py`, never edited by hand**;
  a failing or empty provider hands over to the next (search never 500s); Urdu/roman-Urdu words are translated (`urdu_aliases.py`, words only, no numbers) before FatSecret/USDA are asked, the local tables get her words first; responses say `provider` +
  `fallback_reason` (`no_api_key|provider_unavailable|no_results`). Meal photo = Phase 6 upload checks, unattached `MediaAsset(category=
  meal_photo)`; engine `recognition.py`: `ai_vision` (default when `DJANGO_OPENROUTER_API_KEY` is set, else `none` =
  no guess; `fake` for tests/api_check) sends **only the fixed prompt + the image** to OpenRouter
  (`DJANGO_MOMCARE_MEAL_VISION_MODEL`, default `google/gemini-3.8-flash`) and **only with her `ai_meal_recognition`
  consent** (else `analysis.status: consent_required`, no call; re-checked on the worker); the model returns names +
  grams + confidence only (parsed/clamped in `parse_items`, ≤8 items) — **every nutrient comes from the food tables**
  (`photo_analysis.py`: name → provider chain → first result with a gram serving, × grams; no match = nutrients null,
  totals `incomplete`). Runs via `enqueue()` task `ai.analyse_meal_photo` (inline without a broker; poll
  `GET photos/{id}/`); any AI failure = `failed`, never a 500. `photos/{id}/estimate/` recomputes her edited list
  (nothing saved), `analyse/` retries; confirm takes `grams` (whole, vs the 100 g serving) and looks every food up
  again. Estimates, labelled so, not reviewed by a dietitian; nothing is logged until she confirms; on confirm the
  photo is kept only with `document_storage` consent, else its bytes go. **Nutrition Score** (`scoring.py`): plain arithmetic over `requirements.py` (cited DRIs, ADA SOC
  2025 §15, NASEM 2019 sodium, WHO 2024 Hb); every counted amount is a lower bound, so missing data never reads as
  good; sodium (hypertension only) is scored only when proven over the limit; nothing logged = `score: null`. Energy
  is not scored (needs weight/height). Conditions come from clinician data only (`conditions.py`: Hb below the
  safety-net line, chronic hypertension or latest BP ≥140/90, `Pregnancy.diabetes == yes`). The weekly care plan's
  nutrition prompt gets `week_summary` lines (counts/averages of the last 7 days, **no food names**). Not reviewed by
  an obstetrician or a dietitian.
  **Water log** (11 Dec 2026, `nutrition/water.py`, `docs/design/2026-12-11-water-log-design.md`): her `/api/my-nutrition/water/`
  (+ `{id}/`, `days/`), drinks only, today/yesterday, soft delete, `client_id` replay; a day's total beside a cited
  REFERENCE (IOM 2005 drinks: 2300 ml pregnancy; after the birth 3100 ml "if breastfeeding" ONLY when her latest postnatal
  visit's feeding answer is exclusive/mixed AND a newborn is `live_birth` -- opt-in, so a bereaved mother never reads it --
  else the women's 2200 ml; hidden when
  `chronic_kidney_disease` is yes) -- never scored, never an alert, never a reading; staff nutrition-log days carry `water`.
- **Real band integration (Phase 15, `docs/design/2026-12-01-phase-15-band-integration-design.md`, runbook
  `docs/band-hardware-runbook.md`)**: backend side only — **no hardware was available, nothing was measured on a real
  band, no model is validated**. Her app reports `firmware`/`hardware_version`/`app_version` on pair, status and
  windows upload (top-level `device`; any other top-level key 400); a change writes a `version_changed` DeviceEvent;
  each window stores `device_firmware`. `unverified_device` = model missing/retired/not validated **or** firmware not
  in `DeviceModel.validated_firmware` (empty list on a validated entry = pre-Phase-15, any firmware); `Device.
  unverified_reason` says which. `clinically_validated`/`validated_firmware` are **never input** (400): only
  `vitals/approvals.py` sets them, from an active `DeviceModelValidation` per model+firmware with evidence — a
  cross-hospital cuff-calibration report that passed (frozen onto it) or a cited published study; grant/revoke
  audited. Cuff calibration (`/api/device-calibration-checks/`, clinicians write, + hospital_admin read): matched to
  the window covering `measured_at`, band minus cuff, voided never deleted; report (`calibration.py`) = bias, SD,
  Bland-Altman limits, ISO 81060-2:2018 criterion 1 (|mean| ≤ 5, SD ≤ 8 mmHg) **judged only on ≥ 255 pairs from ≥ 85
  women**, stated as screening, not validation; HR not judged. `window_replay.py` + `manage.py replay_band_recording`
  replay a per-second CSV/JSON through `ingestion.py`'s own functions (coverage, threshold sweep, median/mean error vs
  `ref_*` columns); tested on synthetic data only. `band_reading` FK has no DB constraint (readings partitioning).
- **Feature switches (Phase 16, X6/A2, `docs/design/2026-12-03-phase-16-foundations-design.md`)**: catalogue
  `core/organization/features.py` (the only key list; `locked` = sign-in, patients, readings, risk/safety net, alerts,
  danger signs, SOS/emergencies, emergency contacts, consents, data rights, notifications — never switchable).
  `ModuleRegistry` row per hospital: **no row = on**, `is_active=False` = off (semantics reversed from the unused
  pre-16 meaning; RLS since `organization.0043`). Enforce with `core/common/gating.py`: `FeatureGatedView`
  (`feature_key`, first base) on every view of a switchable feature, `feature_enabled()/require_feature()` in tasks
  and sweeps; refusal **403 `feature_disabled`** (was an unused 503). Read cached per hospital (ORG_STATUS_CACHE_SECONDS,
  cleared on save) under the bypass with an explicit hospital filter. Only the platform admin switches
  (`/api/platform-admin/features/`, `…/hospitals/{id}/features/{key}/`, audited); staff read
  `GET /api/organization/me/features/`; her `/auth/me` and `/my-home` carry `features` (her app: global
  `MOMCARE_APP_FEATURES_ENABLED` AND hospital). The **staff `/auth/me` is pinned key for key** (test_me) — never add
  keys to it. `ai_care_plans` off = safe generic plan, no AI call (medicines/notes keep their plan). A new switchable
  feature: add the key, gate its views and producers, add it to `GATED` in `visits/tests/test_phase16_feature_gates.py`.
- **Metering (Phase 16, X11)**: `AuthEvent` (`core/users/auth_events.py::record`, the only writer; login ok/failed/
  locked out, MFA failed, refresh replay, session revoked, reset requested, password changed): never the email
  (HMAC-SHA256 with SECRET_KEY) nor the full IP (/24, /48 from DRF's `NUM_PROXIES` ident); append-only trigger;
  pruned after `MOMCARE_AUTH_EVENT_RETENTION_DAYS` (90). `AIUsageEvent`: every AI call site runs inside
  `core/ai/usage.py::ai_usage(feature, organization_id)`; `openrouter_client` notes each HTTP attempt (tokens, the
  provider's `cost` via `usage: {include: true}`, null when absent — never estimated, latency, status) and rows are
  written on commit under the bypass. **Never prompt or output text.** A call outside a block records
  `unattributed`; worker threads need `bind_context()`.
- **Shared helpers (Phase 16)**: `core/common/sync.py` (X7 offline batches: client_id UUID idempotency,
  ≤100 items/1 MB gzip, per-item savepoint, created|duplicate|rejected|conflict, client time −30 d..+5 min,
  `base_updated_at` conflicts; band uploads share its `read_json_body`); `core/common/pdf.py` (X8: every PDF,
  embedded DejaVu Sans, Latin-extended OK, **Urdu not shaped** — English PDFs; the Phase 18 spike found ReportLab +
  uharfbuzz + Noto Naskh shapes pure Urdu but crashes on some strings and breaks mixed-script punctuation: not shipped).
- **Obstetric history (C6)**: `Pregnancy.FACTOR_FIELDS` + `previous_pph`, `previous_stillbirth`,
  `chronic_kidney_disease`, `autoimmune_disease` (tri-state), `previous_birth_date`; `core/patients/risk_factors.py`
  derives the interpregnancy interval (<24 months flagged, WHO 2005; unknown without dates, never "no"). Pregnancy
  payloads carry `risk_factors`, patient list `risk_factor_count`; `GET /api/patients/{id}/pregnancies/prefill/`
  only suggests. **The risk engine never reads any of it** (tested).
- **Antenatal visit (C2, `modules/pregnancy/visits`, label `visits`)**: `ClinicalVisit` (feature `antenatal_visits`);
  visit vitals go through **`vitals.services.record_manual_reading()`** — the reading POST's body moved there
  unchanged — so a visit BP makes exactly one reading + one assessment; never a second reading path. Clinicians
  write (not hospital_admin), 24 h correction window (never the reading), never deleted; flags (FHR outside
  110-160, proteinuria 1+ with BP ≥140/90) are display only. `weight_gain.py` = IOM 2009 Table S-1 (WHO BMI
  cut-offs, band shape a labelled builder's call); `Pregnancy.height_cm`, `pre_pregnancy_weight_kg/_source`.
  Her `GET /api/my-visits/`: when, where, weight, BP — never notes. Location prefetched (transfer rule).
- **ANC schedule (Phase 17, C1, `docs/design/2026-12-03-phase-17-clinician-day-design.md`)**: `visits/schedule.py`
  (pure) derives each WHO contact's status from the EDD + visits' `contact_number` (window rule **ours, labelled**:
  due prev target+1 w .. target+1 w 6 d, contact 1 ..12+6; overdue until the next target; missed at the next
  target, once a later contact is done, or `before_booking`); `visits/services.pregnancies_with_overdue_contact` is
  the same rule as SQL (a test checks they agree on every boundary — change both or neither). The visit `checklist` =
  `schedule.CHECKLIST` codes (each names its WHO ANC 2016 rec.) → done|not_done|declined|not_applicable.
  `GET /api/pregnancies/{id}/anc-schedule/`, her `GET /api/my-anc-schedule/` (+ `next_contact` on her home).
- **Clinical reminders (Phase 17, C5, `modules/pregnancy/reminders`)**: gdm_screen, aspirin_review, td_vaccination,
  ifa_counselling (`catalogue.py`, cited); **never prescribe, order or close themselves** — only a clinician's
  `ClinicalReminderAction` (append-only, latest wins) changes the state; a glucose value is shown, never acted on;
  no reminder creates a medicine (tested). `services.state_of` and `pregnancies_with_due_reminder` (SQL) must agree
  (tested). Feature `clinical_reminders`.
- **Tasks and handovers (Phase 17, C7, `modules/pregnancy/clinical_tasks`)**: not alerts (no ladder, no email;
  in-app `task_assigned`/`handover_received`). Handover prefill is deterministic (not AI). Handovers immutable once
  submitted. Her patient row on a task/item is read through a hospital-filtered prefetch (`her_rows`) — after a
  transfer the copied `patient_name` stands in. Feature `clinical_tasks`.
- **Alert response times (Phase 17, C8)**: `GET /api/reports/alert-response/?group_by=clinician|location|level|source`,
  reach = `reports/scope.py`, DB aggregates (fixed query count), durations from `escalation_clock_start`; export
  `report=alert_response`.
- **The episode and its end (Phase 18, X1, `docs/design/2026-12-03-phase-18-birth-postnatal-design.md`)**: the
  episode runs to postnatal **discharge**; `status` stays `active` after the birth. A `BirthRecord` (reverse
  `pregnancy.birth_record`, `select_related` it on lists) makes `phase` postnatal — derived in `obstetrics.py`, never
  stored; gestational age is **frozen at the birth**; risk payloads add `phase`; **the risk engine is unchanged**.
  **`delivery.services.end_episode()` is the only way an episode ends** — `POST /api/pregnancies/{id}/discharge/` AND
  the pregnancy PATCH when `status` leaves active (core via importlib): **409 `live_alerts`** while any alert is live
  (never closed silently; `RESOLUTION_PREGNANCY_ENDED` stays unused), returns a hospital band (NGO loan stays), stamps
  `discharged_*`. No new alert is raised on an ended episode (`alerts.services._episode_open`, FOR KEY SHARE vs the
  discharge's FOR UPDATE; `raise_source_alert` returns None, never raises — an SOS must not fail) and the sweep skips
  ended pregnancies. Antenatal-only consumers check the phase (ANC schedule, the four Phase 17 reminders, weekly AI
  care plan, tips; an ANC visit after the birth is 409). After discharge her home is `enrolled: true, pregnancy: null`.
- **Birth and postnatal care (Phase 18, C3, `modules/pregnancy/delivery`, locked feature `postnatal_care`)**:
  `PUT /api/pregnancies/{id}/birth-record/` (clinicians; 72 h corrections; babies by `order`, never removed); the
  newborn is not a patient. Postnatal visit = `ClinicalVisit(kind=pnc)` (needs the birth; findings, per-baby checks,
  FP counselling = a record, never a prescription; gated by kind, not by `antenatal_visits`). WHO 2022 contacts
  (`pnc_schedule.py`, status rule ours) + `pregnancies_with_pnc_contact_due` SQL (tested equal). Danger signs are
  phase-aware (`?phase=antenatal|postnatal|newborn`, none = antenatal as before); a baby's sign raises a symptom alert
  on HER pregnancy ("Newborn: …"); what she may report follows her phase (400 `sign_not_for_phase`).
- **EPDS / PHQ-9 (Phase 18, C4, `modules/pregnancy/mental_health`, feature `mental_health_screening`)**: instruments in
  code with their licence notices (EPDS English only — no home-made translation; PHQ-9 official Urdu still to be
  transcribed); answers = option indexes, append-only. A self-harm answer > 0 (EPDS 10 / PHQ-9 9) → High alert,
  **source `mental_health`: never emailed to family** (`email_family` returns first), her app reads "Your care team
  will contact you", the reason never says what she answered. Totals ≥ threshold (EPDS 13, PHQ-9 10) → care activity
  `mental_health_follow_up` until a clinician records a `ScreeningFollowUp` of that screen. Clinicians only; she sees
  answers + date, never a score/label; executive report counts 1–4 as "<5". `epds_screen` reminder: once antenatal
  (from booking), once postnatal (from day 14); `pnc_contact_due` is a derived, action-less reminder row.
- **Printouts (Phase 18, C9, feature `printouts`)**: `POST /api/pregnancies/{id}/printouts/` (any staff), her
  `/api/my-printouts/` (antenatal card any time, discharge summary once discharged, only her own requests): PDF via
  `core/common/pdf.py`, `MediaAsset(category=clinical_printout)` with **no patient**, signed link, expires
  `MOMCARE_PRINTOUT_HOURS`. **Screening answers are never printed.** English only.
- **Her app's companions (Phase 19, P1-P3, `docs/design/2026-12-03-phase-19-patient-app-design.md`)**: the
  baby-movement log is **not a kick counter** (no numeric limit: WHO ANC 2016 B.2.1, RCOG GTG 57); `less_than_usual`
  or `none` ALWAYS files `reduced_fetal_movement` through `symptoms.services.create_report` in the same transaction
  (the one High symptom alert; never a VitalReading, never a risk change); enrolled, from 24+0 weeks (gestation on the
  session's day; unknown dating never blocks), until the birth; `client_id` replay = the stored row, nothing filed
  again. Contraction sessions are **arithmetic only** (no alert, no verdict from a number; the sourced "contact now"
  text before 37 weeks whatever the numbers). Birth plan (JHPIEGO BP/CR, PCPNC C14): PUT replaces it; draft on her
  account before enrolment, attached to her open pregnancy by `companion.services.link_unattached_plan` (called from
  `onboard_from_join_request` and `create_pregnancy` via importlib, and on read); references her EmergencyContact ids,
  never copies; `ambulance_cover` = yes/no/unknown from `emergencies.services.ambulance_cover_for` (no NGO data);
  clinicians review (`changed_since_review` from `edited_at`). Features `fetal_movements`, `contraction_timer`,
  `birth_plan`; sourced text `GET /api/meta/fetal-movement-guidance/`, `/api/meta/labour-guidance/`.
- **Family access (Phase 19, P4)**: consent `family_access` (D22) recorded with her first invitation, checked on EVERY
  family read; withdrawing it (consent signal `consents.consent_changed`), revoking a grant or closing her account
  revokes and signs a family account out (`AuthSession.REVOKED_FAMILY_ACCESS`; a patient follower keeps her own app).
  Invitation = staff-invite pattern: passwordless `family_member` account (an existing family/patient account is
  reused and must accept signed in; staff/NGO/platform address → 409 `address_not_available`, never why), own
  grant-bound 72 h token (`family/tokens.py`; invitation age also checked), link opens the app. **Five fixed views
  only** (`pregnancy_progress`, `appointments`, `birth_plan`, `alerts`, `emergency`), built field by field in
  `family/payloads.py` under the bypass -- never readings, risk or alert level, labs, documents, notes, care plans,
  screenings, her surname or record ids; **never a `mental_health` alert** (listing or in-app notice). In-app
  `family_alert` notice on a High alert only with the `alerts` view AND her `family_alerts` consent; the Phase 7 email
  is unchanged. The follower's account has no tenant: read it inside the bypass (a hospital session drops the row).
- **NGO field work (Phase 21, N1/X5/X7, `modules/pregnancy/community`, `docs/design/2026-12-04-phase-21-ngo-field-design.md`)**:
  the NGO's own register (`CommunityMember`: never a patient, may have no account or hospital); a woman is registered
  only WITH her NGO-side `community_outreach` consent (`CommunityConsent` + append-only events, `services.record_consent`
  the one writer, wording versions `MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS`), her home's coordinates only with
  `home_location`; withdrawing `community_outreach` de-identifies her in place (name, phone, village, DOB, home, app link,
  visits' notes, checklist text answers + check-in cleared, her name replaced in task titles, a cancelled referral's note;
  an offline GRANT recorded before her newer withdrawal is kept as history only, never current (a withdrawal always applies); counts kept; irreversible -- register her again). Field app `/api/ngo/field/`
  (`IsNgoFieldStaff`): bootstrap, `sync` (first user of `core/common/sync.py`: member|consent|visit|screening|referral|
  survey_response, `member_client_id` names a woman from this or an earlier batch, nested rows take uuid5 client ids of
  their visit, a refused item keeps nothing), `changes?since=` (every `server_time` is 2 minutes back, `field_views.SYNC_OVERLAP`: rows still committing are sent
  again, never skipped), link code (6 digits, HMAC stored, 15 min, single use;
  she enters it at `POST /api/my-community/link/`). Danger signs = the existing catalogue's codes; field advice is our
  wording (`FIELD_ADVICE`); **no hospital alert**; a sign without a referral opens an `NgoTask`. Screenings: `VITAL_LIMITS`
  + `safety_net.evaluate()` platform rules only, `gestational_weeks=None`; **never a VitalReading**. Visits/screenings
  immutable (DB triggers); a check-in > 500 m from her home is a flag, never a refusal. `NgoTask` subject = device XOR
  community_member (types `referral_follow_up`, `danger_sign_follow_up`). Portal (`IsNgoMember`): community members (PATCH
  with `base_updated_at`, 409 conflict), home visits, checklists (admin; frozen once published), referrals, surveys.
- **Community referral (Phase 21, N2, `community/referrals.py`, hospital switch `community_referrals`)**: needs her
  per-referral acknowledgement (+ her `community_outreach` consent); carries a FROZEN summary (identity, area, expected
  month, danger signs, the NGO's screening labelled "Measured by ‹NGO›… measure again"); urgency never below the worst
  sign; one open per woman per hospital. The hospital (`/api/community-referrals/`: admin all, others their branches +
  unbranched; acknowledge/outcome = hospital_admin|care_manager) answers with a CATEGORY only (fixed list, no free
  text); **enrolment = `POST /api/patients/` with `community_referral`** (beside `join_request`), one transaction with
  `mark_enrolled` (core via importlib) writing the hospital-only `CommunityReferralLink`. The NGO reads status +
  "Enrolled at ‹hospital› on ‹date›", never a patient/pregnancy id, MRN or anything clinical (key- and value-absence
  tested). Not an alert: notification to admins + the branch's care managers; `dashboard-kpis.community_referrals_pending`
  (null when off); `did_not_attend` opens an NGO follow-up task. Picker: `/api/ngo/hospitals/?purpose=referral`.
- **NGO operations (Phase 22, N3-N7, `docs/design/2026-12-04-phase-22-ngo-operations-design.md`)**: **camp screening**
  (`community/camps.py`) = `ScreeningResult(context=camp)` through the field sync's own handler (portal batch
  `/api/ngo/camps/{id}/screenings/` + field item `camp_screening`): a register member WITH consent, else an anonymous
  walk-in (counts only, no referral possible); platform safety net only; Medium/High return `referral_prefill` -- a person
  sends it (`POST /api/ngo/referrals/` with `screening`, saved as `CommunityReferral.screening`); never a reading or
  alert; camp figures `<5`. **Supplies** (`supplies`): stock on hand = the ledger's SUM (never stored), sign follows kind
  (CHECK), item row locked per movement; portal 409 `insufficient_stock`, field `distribution` items kept even below
  zero (`allow_negative`); a distribution is a programme record, never a prescription. **Ambulance GPS**
  (`emergencies/tracking.py`): fixes only while the ambulance is committed to a case (server finds it) AND the NGO's
  grant is live (409 `no_live_case` / `access_ended`), idempotent on (ambulance, recorded_at); crew app
  `/api/ngo/field/ambulance/` (+`positions/`), portal relay `/api/ngo/ambulances/{id}/positions/`, owner track
  `/api/ngo/emergencies/{id}/track/`; **ETA derived on read** (`routing.py`: `straight_line` default = haversine × 1.4 at
  30 km/h, `estimate: true`; `osrm` with `MOMCARE_ROUTING_OSRM_URL`, falls back `provider_unavailable`), refreshes
  `eta_at` + `eta_provider`; her app gets the ETA and (21 Dec 2026, `tracking.her_ambulance_position`) the latest fix while dispatched/en_route AND the grant is live -- never the track --, the hospital + the latest fix, the owner the track; prune after
  30 days (first/last kept). **NGO-raised case**: `POST /api/ngo/referrals/{id}/emergency/` from an open EMERGENCY
  referral, owned at once (`source=ngo_field`, basis `ngo_recorded`), never routed. **Rota/training** (`rota.py`): no
  overlapping shifts per person (crew row lock), on duty derived, never changes the ambulance's status; a record
  verified by someone other than its holder; `generate_ngo_tasks` opens/closes `low_stock` and `certification_expiring`
  tasks (+ NGO notifications). **Impact report** (`/api/ngo/reports/impact/` + `export/?format=pdf|csv`): de-identified
  (identity-key test), `<5` on people/events, a share only if both parts safe, SDG 3.1 context with 3.1.1/3.1.2
  `not_computable`, per-section `scope`, fixed query count, never survey free text.
- **Feedback surveys (Phase 21, N8, `outreach/surveys.py`)**: admin builds, questions frozen once open; responses
  ANONYMOUS (no identity stored: per-survey HMAC `respondent_key` stops a second answer); results "<5" for 1-4, a
  rating's mean only over 5+, free text NGO admin only. Her `/api/my-surveys/` (linked record), field `survey_response`.
- **Teleconsult (Phase 19, C10, feature `teleconsult` → needs `appointments`)**: `mode` in_person|video on slots and
  appointments (not a new type); booking a video slot needs `video_terms_acknowledged: true` per booking (DB CHECK);
  room = 32 random hex chars from the provider (`appointments/video.py`: `jitsi` default on
  `MOMCARE_VIDEO_JITSI_BASE_URL`, labelled a demo service while it is public meet.jit.si; `none` = phone call). The
  link leaves **only** through `GET /api/appointments/{id}/join/` (the appointment's own clinician) and
  `/api/my-appointments/{id}/join/`, 15 min before start to 30 min after end, audited; never in lists, emails or
  notifications. No chat in the call, no recording (written messages: care messaging only).
- **Content override layer (Phase 20, A4/X10, `docs/design/2026-12-04-phase-20-content-support-design.md`)**: kinds
  `tip`, `weekly_content`, `consent_text`, `email_template`, `danger_sign_text`, `crisis_helpline`. **Code defaults
  always stay**; a published `ContentVersion` overrides its key only while it passes its kind's checks, **re-run on every
  read** (`content.services.resolve*`; a broken one → the default + a log line with the version id only, never text).
  draft → submitted → approved → published → retired (republish = rollback) | rejected; every step audited (target
  `content`); approve/publish render-test; `MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED` (default False) = another admin
  approves. A DB trigger makes a version **immutable once submitted**, never deleted, and a published consent text
  never leaves `published`. Emails: the overridable ones (invites, reset, verification, hospital/NGO decisions, her
  appointment reminder, support reply) render through `common/email_templates.render` — bare `{name}` slots from a
  per-email whitelist only, required ones (`{link}`, `{code}`, a reason) enforced; senders go through
  `mail.send_template`. **Locked** (not in the catalogue, refused by name): alert, family and ops emails, the family
  invitation. Danger signs: labels/advice only — codes, severities, sources, phases locked; overrides change what SHE
  reads (catalogue, her report, her feed), never the alert's reason. Consent texts: new versions only, never retired.
  Crisis helplines: per country, **no seed** (an invented number is worse than none), shown in her screening support
  and `GET /api/meta/crisis-helplines/`. New overridable content = a `ContentKind` registered from the owning app.
- **Weekly content (Phase 20, P5, feature `weekly_content`)**: `WeeklyContent` (pregnancy 4-42, postnatal 1-6; seed =
  19 sourced weeks, the rest is content work, never invented), her `GET /api/my-weekly-content/` (this week + next,
  from her EDD or her birth). Urdu audio: console `POST …/content/weekly_content/{key}/audio/` → `MediaAsset(category=
  content_audio)` (no hospital/patient, never expires), bytes checked (`validation.check_audio_upload`: MP3/M4A/OGG;
  `check_upload` still refuses audio), lands on a draft (approval as usual), served by a 5-min signed link with no
  access-audit row (not personal data). No recording exists yet.
- **Announcements and support desk (Phase 20, A5)**: announcements computed per caller on read (portal, role,
  hospital/NGO) — **never fanned out** into notification rows; `GET /api/announcements/`, `…/{id}/dismiss/`; console
  `/api/platform-admin/announcements/…` (draft → published → withdrawn). Support: hospital staff + NGO admin/coordinator
  `/api/support/tickets/…` (tenant admins see all, others their own; another's = 404); console
  `/api/platform-admin/support/tickets/…` (assign, reply, `is_internal` note, status, **redact**). **No PHI by design**:
  no attachments or record links; `confirm_no_patient_details: true` required; `support/phi.py` refuses national-ID
  shapes and (hospital staff) exact matches of their own patients' MRN/national ID/phone/email — names are NOT
  screened (said in the doc), so a slip is redacted (the one UPDATE the message trigger allows, once). Platform admins'
  notifications (`support_ticket_*`) read at `/api/platform-admin/notifications/` (their accounts have no tenant: read
  them under the bypass).
- **Plans and billing (Phase 23, A1, `docs/design/2026-12-04-phase-23-admin-design.md`)**: **billing never limits
  clinical care (X14)** — no status, limit or unpaid invoice is checked in any request path (tested on readings, alerts,
  the record); `included` = soft limits shown beside usage. Usage is **derived** per UTC calendar month
  (`billing/usage.py`, one grouped query per counter: active pregnancies, readings by source, AI calls + the provider's
  reported cost — never estimated, never priced —, sent outbox emails, stored MB and staff seats as snapshots). A draft
  invoice is a live preview; **issue freezes** usage, prices, lines and subtotal (`MC-YYYY-NNNNN`, advisory lock), only
  for an ended month outside the trial; one live invoice per hospital-month; paid never voided; PDF rebuilt from the
  frozen lines, signed link only. Plan `feature_keys` is a record, never applied (switching stays per-feature). No
  payment gateway (`payments.py` interface only; mark-paid by hand). Hospital admins read `/api/organization/me/
  subscription|invoices/` (never drafts or console notes).
- **AI usage and security centre (Phase 23, A3/A6)**: `/api/platform-admin/ai-usage/` and `/security/overview|
  auth-events/` are DB aggregates with fixed query counts (tested) and carry **no prompt, answer, email address or
  email hash** (tested); accounts by id/name/role/tenant. **Admin IP allow-list** (`platform_admin/ip_rules.py`):
  enforced only while a `PlatformAdminIpRule` is active, at sign-in (before any token), every console request
  (`IsPlatformAdmin`) and all of `/admin/` (`PlatformAdminIpMiddleware`) → 403 `ip_not_allowed` + `AuthEvent
  ip_refused` (the console refusal's event is written by the middleware after DRF's rollback). A change that shuts out
  the caller's own address needs `confirm_lockout: true`; break-glass `DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_
  DISABLED=true`. Never touches hospital/NGO/app accounts.
- **Bulk onboarding (Phase 23, A7, `core/bulk_import`, feature `bulk_import`, hospital_admin)**: every row through the
  single endpoints' **own serializers and services** (`StaffOnboardSerializer` + `onboard_staff` + the invitation;
  `PatientCreateSerializer` + `onboard_patient(schedule_summary=False)`) — never a second set of rules. **The upload is
  always a dry run that calls no service** (tested with them patched to fail); run only a dry run with **no** error,
  same stored bytes (SHA-256 re-checked, 24 h expiry), each row re-validated in its own savepoint. New patients' AI work
  waits for the ai-sweeps cron (`common/tasks.py::ai_work_deferred`: a first-visit reading would otherwise run the
  summary and care plan inline); scoring and alerts are immediate. ≤ 1 MB, ≤ 200 rows, UTF-8. **Reports never echo a
  value** (a message containing a cell becomes generic); CSVs formula-safe. Consents are never importable.
- **Compliance and retention (Phase 23, A8)**: hospital exports `audit_log` (CSV, whole hospital, ≤ 366 days) and
  `consent_report` (per patient, `never asked` shown) are hospital_admin only like `patient_list`; console
  `/api/platform-admin/activity/export/` (CSV, signed link, audited) and `/compliance/consents/` (**counts only**).
  **`common/retention.py` is the one catalogue**: fixed rules (clinical records never deleted, audit logs kept, 24 h
  unsaved uploads/bulk files) vs operational periods a platform admin may change inside code bounds
  (`/api/platform-admin/retention/{key}/`, reason, audited); every prune command, `cleanup_media` and every generated
  file read `retention.effective(key)` — never the setting directly.
- **Her AI assistant (21 Dec 2026, `modules/pregnancy/assistant`, no models, `docs/design/2026-12-21-patient-ai-assistant-design.md`)**:
  her `GET /api/my-assistant/` (status, `enrolled`, `questions_left_today`) and `POST /api/my-assistant/ask/` (`IsPatient` via
  `HerView`). **Enrolled women only** (owner, 21 Dec 2026: a fixed rule in `assistant/api/views.py`, never a setting -- before
  enrolment 403 `enrolment_required`, the app-wide list is not read). Switch `ai_assistant`: her hospital's (`FeatureGatedView`, 403); consent `ai_assistant` (D22, 409 `consent_required`, checked every ask);
  throttle scopes `assistant` 3/day (30 with Plus, below) + `assistant_burst` 5/min per account, counted by the view only after consent and the
  500-character check (`assistant/throttles.py`). Self-harm words → `crisis` (helplines for her country from the content
  layer, none seeded) and danger signs (`screening.py`: the catalogue's en/ur labels + keywords) → `danger_sign` with the
  catalogue's advice (without "your care team has been told") -- **neither reaches the AI**. Sent: a fixed system text +
  her question with identifiers and her own name stripped (`core/support/phi.py`'s patterns, imported) + her phase and
  week number, nothing else (`MOMCARE_ASSISTANT_MODEL`, 15 s, `ai_usage("assistant")`). `checks.py`: a dose unit or
  diagnosis phrasing → `not_answered`, the `[[URGENT]]` token → `danger_sign`, answers cut at 1200 chars; no key / a
  failure → `unavailable` (200). **Nothing is stored or logged**: no history, no staff view, no alert from a question.
- **MomCare Plus (26 Dec 2026, `core/billing/plus.py`, `docs/design/2026-12-26-momcare-plus-design.md`)**: free / Plus per
  rolling 24 h = 3 / 30 assistant questions, 1 / 10 meal scans. `PlusGrant` (organization XOR user, platform-only RLS) is given
  only in the console (`/api/platform-admin/hospitals|users/{id}/plus/`, audited); **no payment is taken** and
  `payments_available` says so. **Never put a limit on safety**: only those two features read `plus`; a danger-sign or
  self-harm question is answered before any limit and never counted. Not counted either: an `unavailable` answer, a scan that
  failed or found no food. Past the day: 429 `daily_limit_reached`; a refused photo is not stored. Her `GET /api/my-plan/`.
- **Care messaging (21 Dec 2026, owner's "safe messaging" decision, `modules/pregnancy/messaging`, `docs/design/2026-12-21-care-messaging-design.md`)**:
  two-way messages between an enrolled woman and her care team; replaces the old "no replies" rule with five safeguards.
  (1) Enrolled only (403 `enrolment_required` before; sending needs her open pregnancy, so after discharge she reads her
  history but cannot send), switch `care_messages` (403 `feature_disabled`; app rollout key of the same name).
  (2) **Every message of hers is owned**: it opens or joins the ONE open `ClinicalTask(source="message")` of her
  conversation (partial unique index; patient row locked), assigned to her care manager, else provider, else nurse, else
  unassigned (admins told), due 24 h after her oldest open message; overdue is in the inbox and `dashboard-kpis`
  (`care_messages_open|overdue|urgent`, null when off). A reply, `handled/`, or completing the task in the task inbox closes
  every open message and the task together; a message task cannot be cancelled (409 `message_task`). (3) Danger words
  (`assistant/screening.py`, imported) → `urgent` + `urgent_reason` danger_sign|self_harm + catalogue codes (never her
  words), her whole care team told in-app at once, her response `show: danger_sign|crisis` (crisis `help` = the assistant's
  `crisis_help`) — **never an Alert** (the ladder comes only from her danger-sign report or SOS). (4) "For anything urgent
  use SOS" is in the API's `status.urgent_notice`. (5) **No message text in any notification, email, task, log or Sentry
  event** (tested with a marker; staff read it only in the portal). Her `GET|POST /api/my-messages/` (`client_id` replay,
  throttle scopes `care_messages` 20/day + `care_messages_burst` 5/min, counted only for a message about to be stored),
  `POST my-messages/read/`; staff `GET /api/care-messages/inbox/?status=open|overdue|urgent|handled&location=`,
  `GET|POST /api/patients/{id}/messages/`, `POST …/messages/handled/`. Text 1–1000 chars (DB CHECK), never edited or
  deleted (trigger; read/handled stamps set once). Transfer: **kept with the sender**, open ones closed `transferred`,
  her task cancelled with her other tasks; her data export holds every message (`care_messages` section).
- **Push notifications (22 Dec 2026, `core/notifications/push.py`, `docs/design/2026-12-22-push-notifications-design.md`)**:
  Firebase Cloud Messaging HTTP v1 as the registered `push` channel of `notify()`; a producer asks for `(IN_APP, PUSH)`
  (the push carries the in-app row's id). **Allow-list `push.PUSH_TYPES`** = `care_message_reply` only: a type not in it
  never pushes, whoever asks; each entry has FIXED words (en + ur by `User.language`), the app route and the Android
  channel (`care_messages`). Payload = those words + `data {type, route, notification_id}` -- **never the notification's
  text, a name or anything clinical** (tested with a marker, fault-injected). A muted in-app type writes no row, so it
  never pushes. Devices: `PushDevice` (token unique, never logged or returned; a token re-registered by another account
  moves to it; `session` = the sign-in that registered it); app accounts only (`portals.APP_ONLY_ROLES`, no superuser
  bypass) `POST /api/my-push-devices/` `{token, platform, app_version?}` 201/200 and `DELETE` `{token}` 204, throttle
  `push_devices` 30/hour. `sessions.revoke()` deactivates that session's devices (so logout does; logout also takes an
  optional `push_token`); `revoke_all` without a kept session (password change/reset, `end_all`, closure, suspension)
  deactivates every device of the account. Credentials `DJANGO_FCM_SERVICE_ACCOUNT_JSON` (+ optional
  `DJANGO_FCM_PROJECT_ID`): unset = off (one INFO line, nothing sent, never raises). The JWT is signed with `google-auth`
  and exchanged at the fixed Google token URL (never the JSON's `token_uri`) over `httpx`; access token cached in memory.
  Job `push.send` through `enqueue()` on the `email` queue (inline without a broker). FCM 404/`UNREGISTERED` deactivates
  the device; any other failure is counted and logged (counts + HTTP status only), never raised.
- **Not built yet** (see the roadmap): `.claude/skills/momcare-*` content; SSE/WebSocket (decided: deferred); a payment
  gateway; tax invoicing.

## Conventions & testing
- Pagination envelope `{count, page, page_size, total_pages, next, previous, results}`
  (`DefaultPagination`; catalogues use `CataloguePagination`, 200/page); viewsets with
  `ordering_fields` use `StableOrderingFilter`. Paginate in the database, never sort a whole
  queryset in Python (alerts and worklist were fixed in Phase 2); list endpoints have query-count
  tests (`core/common/tests/test_phase2_query_counts.py`).
- Request bodies (12 Dec 2026): `DEFAULT_PARSER_CLASSES` starts with `core/common/parsers.SafeJSONParser` -- a JSON body is an
  object (a list is 400), never holds a NUL or a lone surrogate, never nests past the recursion limit; a view that names its own
  parsers uses it, never DRF's `JSONParser`. Form and multipart bodies use `SafeFormParser`/`SafeMultiPartParser` (same
  NUL rule, file names too) and a JSON value inside a form uses `SafeJSONField`, never DRF's `FormParser`/`MultiPartParser`/`JSONField`. `RefuseNulQueryMiddleware` answers 400 to a NUL in an `/api/` query parameter.
- `test.py` never overrides `DATABASES` — tests run on Postgres like production. Mostly
  API-level integration tests, nothing mocked; `momcare_model`/`escalation.py`/`regions.py`
  are pure-function tests. `conftest.py` clears the throttle cache between tests.
- Security tests are validated by **fault injection** — when adding a protection, prove its
  test fails without it.
- `manage.py demo_setup [--reset-alerts]` — walkthrough data; refuses with `DEBUG` off; skips
  superusers/platform admins (never pass `--include-admins` unless asked).
- `manage.py simulate_band --email <patient> --scenario normal|gradual_hypertension|sensor_dropout|
  offline_buffering|out_of_order [--setup-only]` — simulated band through the real ingestion
  service (DEBUG only); `scripts/band_simulator.py` does the same over HTTP in mobile token mode.

## Deployment
Live: frontend `https://momcare.solutions` (Vercel, auto-deploys `main`), API
`https://api.momcare.solutions`. Read `DEPLOY.md` before touching anything deployment-related.
**A merge to `main` deploys only `web`.** `worker`, `beat` and `ocr-worker` have no auto-deploy: after every backend
merge deploy all three at the same commit, then check `/health/` and run `rls-check` (`docs/HANDOFF.md` §4). "Live"
means all four services show main's commit.

## Read the reference (`docs/CLAUDE-reference.md`) before changing…
| Area | Section in the reference |
|---|---|
| Any model/viewset tenancy | "Tenancy", "Scoping paths" |
| Moving apps between core/modules, app_label questions | "Devices, readings, risk and alerts live under modules/pregnancy/" |
| Patients/staff/monitoring/vitals/analytics serializers & endpoints | "Apps and what each owns" (big table) |
| Risk model, thresholds, per-reading storage, alerts | "The risk model…", "Risk scoring…", "One RiskAssessment row per reading", "Scoring and alerting are one transaction" |
| review/escalate/bulk-review, permission audit | "Risk review workflow" |
| Dashboard KPIs, Care Activities | "Care Activities" |
| Sign-in / phone handling | "Sign-in is email only" |
| Regions, gestational age, care-team placement | their own sections of the same names |
