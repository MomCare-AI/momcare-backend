# MomCare Backend Roadmap: Phase 0 to the End

**Date:** 2026-12-01
**Status:** Approved for building on 1 Dec 2026 ("complete the entire backend by following all phases"). Each phase is one stacked branch and one PR into `main`; the user merges.
**Scope:** the Django backend for every client: the hospital clinical portal (web), the NGO portal (web), the super-admin console (web) and the patient app (Flutter). The frontends are not built here, but each phase lists what they need from the API.

This file is the **single place that tracks progress**. Update the tracker whenever a phase starts, changes or finishes. Each phase also gets its own design doc (`docs/design/`) and implementation plan (`docs/superpowers/plans/`) when it starts, following the repo's existing convention.

---

## Progress tracker

| Phase | Name | Size | Status | Design doc | Plan |
|---|---|---|---|---|---|
| 0 | Baseline repair: AI back online, Railway check, docs | S | Done (merged 1 Dec, live) | `2026-12-01-phase-0-baseline-repair-design.md` | in the design doc |
| 1 | Validation and security hardening | M | Done (merged 1 Dec, live) | `2026-12-01-phase-1-validation-security-design.md` | in the design doc |
| 2 | Background jobs and request-path cleanup | M | Done (merged 1 Dec, PR #27, live) | `2026-12-01-phase-2-background-jobs-design.md` | in the design doc |
| 3 | Data bounds, clinical safety net and steady alerts (risk engine v2) | L | Done (merged 1 Dec, PR #28, live) | `2026-12-01-phase-3-safety-net-design.md` | in the design doc |
| 4 | Mobile app foundations: authentication, sessions, consents | M | Done (merged 1–2 Dec, PR #29, live) | `2026-12-01-phase-4-mobile-auth-design.md` | in the design doc |
| 5 | Device data ingestion with 5-minute windows (simulator) | L | Done (merged 1–2 Dec, PR #30, live) | `2026-12-01-phase-5-device-ingestion-design.md` | in the design doc |
| 6 | Documents, media and EasyOCR (form pre-fill and lab review) | L | Done (merged 1–2 Dec, PR #31, live) | `2026-12-01-phase-6-documents-ocr-design.md` | in the design doc |
| 7 | Notifications and email alerts (incl. family) | M | Done (merged 1–2 Dec, PR #32, live) | `2026-12-01-phase-7-notifications-design.md` | in the design doc |
| 8 | Clinical workflows: symptoms, medicines, appointments, instructions | L | Done (merged 1–2 Dec, PR #33, live) | `2026-12-01-phase-8-clinical-workflows-design.md` | in the design doc |
| 9 | Super-admin console | L | Done (merged 1–2 Dec, PR #34, live) | `2026-12-01-phase-9-super-admin-design.md` | in the design doc |
| 10A | NGO portal: onboarding, members, bands, applications | L | Done (merged 1–2 Dec, PR #35, live) | `2026-12-01-phase-10a-ngo-portal-design.md` | in the design doc |
| 10B | NGO portal: emergencies, ambulances, camps, programmes, reports | L | Done (merged 1–2 Dec, PR #36, live) | `2026-12-01-phase-10b-ngo-emergencies-design.md` | in the design doc |
| 11 | Patient transfer between hospitals | M | Done (merged 2 Dec, PR #39, live) | `2026-12-01-phase-11-patient-transfer-design.md` | in the design doc |
| 12 | Analytics, reports and exports | M | Done (merged 2 Dec, PR #40, live) | `2026-12-01-phase-12-reports-design.md` | in the design doc |
| 13 | Scale and operations | L | Done (merged 2 Dec, PR #41, live) | `2026-12-01-phase-13-scale-ops-design.md` | in the design doc |
| 14 | Nutrition daily logging (to confirm) | L | Done (merged 2 Dec, PR #42, live); AI meal-photo recognition addendum In review | `2026-12-01-phase-14-nutrition-design.md` | in the design doc |
| 15 | Real health-band integration (backend side; hardware steps deferred) | L | Done (merged, PR #43; hardware steps deferred) | `2026-12-01-phase-15-band-integration-design.md` | in the design doc |
| 16 | Foundations and the antenatal visit (feature switches, new-role plumbing, metering, obstetric history, visit form + IOM weight gain) | L | Done (merged, PR #53, live) | `2026-12-03-phase-16-foundations-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |
| 17 | ANC schedule, clinical reminders, task inbox + SBAR handover, alert response times | L | Done (merged, PR #54, live) | `2026-12-03-phase-17-clinician-day-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |
| 18 | Birth, postnatal care and discharge; EPDS/PHQ-9; antenatal card and discharge summary PDF | L | Done (merged, PR #55, live) | `2026-12-03-phase-18-birth-postnatal-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |
| 19 | Patient-app companions (movement log, contraction timer, birth plan), family access, teleconsult | L | Done (merged, PR #56, live) | `2026-12-03-phase-19-patient-app-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |
| 20 | Content management with approval, weekly content with Urdu audio, announcements and support desk | L | Done (merged, PR #57, live) | `2026-12-04-phase-20-content-support-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |
| 21 | NGO field workers with offline home visits, community referral loop, feedback surveys | L | Done (merged, PR #58, live) | `2026-12-04-phase-21-ngo-field-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |
| 22 | NGO operations: camp screening, supplies, live ambulance GPS + ETA, crew rota and training, impact report | L | Done (merged 4 Dec, PR #59, live) | `2026-12-04-phase-22-ngo-operations-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |
| 23 | Admin: plans and billing records, AI cost, security centre, bulk CSV onboarding, compliance exports | L | Done (merged 4 Dec, PR #60, live; last phase of the expansion) | `2026-12-04-phase-23-admin-design.md` (master: `2026-12-03-phases-16-23-design.md`) | in the design doc |

**Sizes:** S ≤ 1 day, M ≈ 2–3 days, L ≈ 4+ days of focused work. These are rough guesses, not commitments.

**Status values:** Not started · In design · In progress · In review · Done (merged) · Deferred.

---

## 1. Why this roadmap exists

The research paper (Tanzania data, Low/High only) is finished. Its techniques now move into the product:
- a guideline-anchored **safety net** beside the ML model;
- **5-minute window medians** for wearable data;
- "every High names the reading behind it".

The product stays **global**: one model trained on the merged Asia, Africa and America data, with Low, Medium and High levels. It is **not** restricted to Africa. The paper's results stay as research validation only.

The scope documents (`Project Documents/SCOPE DCOUMENT.pdf`, `MOMCARE FEATURE.docx`, `MOMCARE WORKFLOW.xlsx` MC-001…MC-073) describe more than the backend does today. The frontend repo has already built the NGO portal and the super-admin console on sample data, and has written their API contracts:
- `momcare_web/docs/ngo-portal-design.md`
- `momcare_web/docs/super-admin-dashboard-plan.md`
- `momcare_web/docs/backend-request-validation-and-email.md`

This roadmap closes those gaps, phase by phase, so that the frontend engineer can wire every screen from the Postman collections.

### Goals

- Every feature in the scope documents (except billing, which is deferred) exists in the API, is tested and is in Postman.
- The system is safe for many hospitals at once: tenancy/RLS on every new table, no PHI leaks, validated input everywhere.
- It is built to grow to hundreds of thousands of patients:
  - no slow AI or OCR work inside web requests;
  - paginated, indexed queries;
  - a plan for time-series volume.

### Non-goals (for now)

- **Billing:** subscriptions, payment gateway, consultation fees, commission. The user decided on 30 Nov: "we will work on it later".
- **Telehealth video**, FHIR/HL7 interfaces, postpartum and neonatal care (the scope limit is 0–40 weeks).
- **Push notifications (Firebase) and SMS.** The user chose email plus in-app for now; Phase 7 leaves a seam for them.
- **Frontend code.** This repo builds only the backend.

Billing, telehealth video and postpartum/neonatal care above, and the Family Member login role in §2's "left out on
purpose" table, were narrowed back into scope on 3 Dec by D27 (Phases 16–23); the narrowed forms are in
`2026-12-03-phases-16-23-design.md` §2.

### Anti-goals (a failure even if it "works")

- A threshold or clinical rule without a named authoritative source.
- An NGO, super admin or another hospital seeing a patient's clinical data outside the rules below.
- A patient typing or editing a vital value herself. Band data forwarded by her phone is allowed (decision D4).
- OCR or AI output saved into the record without a human pressing Save or Verify.
- Claude or any AI named as a collaborator anywhere in the repo or its commits.

---

## 2. Decisions so far

### Decided by the user

| # | Date | Decision |
|---|---|---|
| D1 | 30 Nov | **NGO portal** = all features in the frontend's NGO design, plus anything better that real programmes use. |
| D2 | 30 Nov | **Billing / business model:** later, not in this roadmap. |
| D3 | 30 Nov | **Safety net:** three levels (Low = normal range, Medium = a bit above or below, High = far above or below), checked on **both sides** of every vital where a source defines that side. One red or two yellow means High (MEOWS rule, from the finalised v5 research design). |
| D4 | 30 Nov | The **patient's phone may forward band data** to the server (`source = device`). She can still never type or edit a value. This narrows CLAUDE.md's "a patient can never record a reading" to *manual entry*. |
| D5 | 30 Nov | **Device data:** a simulator now; the real band in the **last phase**. |
| D6 | 30 Nov | **Data bounds hierarchy:** patient → location → organisation → platform, like Neuro_RPM's DataBound but with a platform level. Staff enter a normal **min/max**; the system works out Medium and High automatically from published guidelines (see Phase 3). |
| D7 | 30 Nov | **Hemoglobin** counts in risk scoring **until the next test** (carried forward). |
| D8 | 30 Nov | **OCR engine:** EasyOCR on our own server. |
| D9 | 30 Nov | **OCR uses:** see the list below this table. Consent forms and prescriptions are out. |
| D10 | 30 Nov | **OCR wait:** a short asynchronous wait is fine. Upload, then poll, then fill the form. Nothing is saved until the user presses Save. |
| D11 | 30 Nov | **Infrastructure:** add a Redis service plus worker service(s) on Railway. |
| D12 | 30 Nov | **Channels:** email (including family members) plus in-app notifications on the web portal and the patient app. No push or SMS for now. |
| D13 | 30 Nov | **AI default model:** `google/gemini-2.5-flash`. The old `gemini-2.0-flash-001` is no longer on OpenRouter. |
| D14 | 30 Nov | **NGO roles:** `ngo_admin` and `ngo_coordinator`. |
| D15 | 30 Nov | **Emergency routing:** every approved NGO covering her area sees the request, and the first to accept owns it. If nobody accepts in time, the hospital is told to arrange transport. |
| D16 | 30 Nov | **No Claude co-author** or AI collaborator line in any commit, PR or repo file. |
| D17 | 1 Dec | **Steady alerts with band data.** Still one risk row per reading (the 27 Sep rule stands). An alert closes only after the vitals stay normal for a sustained period (exact length set in Phase 3), or when a clinician resolves it. A late, older reading can never close a newer alert. The review queue shows level *changes*, not every row. |
| D18 | 1 Dec | **Enrolment is required for monitoring.** Band data, symptom reports and lab reviews need her hospital pregnancy. Before enrolment she can still apply for an NGO band, see camps and press SOS. A band has one owner (a hospital or an NGO); the NGO sees only battery and last sync, never readings. |
| D19 | 1 Dec | **The risk level comes only from the defined features** (vitals, hemoglobin, glucose, age, stress, activity), through the model and the safety net on those vitals. Symptom reports and SOS **never change the risk level**: they raise their own alerts or emergency cases (alerts gain a `source`). |
| D20 | 1 Dec | **Inputs are always present.** The band supplies stress and activity scores. Hemoglobin and glucose are **compulsory at the first visit** (onboarding) and are carried forward until the next test. Age comes from her date of birth, which is therefore compulsory. The model scores every window. |
| D21 | 1 Dec | **After hours:** the existing escalation ladder runs 24/7 (assigned doctor → clinical team → hospital admin, in the portal plus email for High). There is no on-call rota. |
| D22 | 1 Dec | **Per-purpose consent.** She agrees to each purpose separately: family alerts, the NGO band programme, emergency location sharing and document storage. Each consent is dated and can be withdrawn, and a feature stays off without it. |
| D23 | 1 Dec | **Global structured addresses from day one:** country → first-level area → second-level area (district) from a world dataset. Units convert for every country (mmol/L, g/L). |
| D24 | 1 Dec | **Patient transfer between hospitals:** her record (patient, pregnancies, readings, risk, documents) moves to the receiving hospital; the sender keeps read-only history (Phase 11). |
| D25 | 1 Dec | **The hospital vouches for its staff.** The platform verifies hospitals only; there is no super-admin queue for individual doctors (MC-047/055 dropped). |
| D26 | 1 Dec | **The live system is demos and testing only.** Backups and failure alerting can stay in the scale phase. |
| D27 | 3 Dec | **Phases 16–23 approved** (clinical record, postnatal care, NGO field work, admin panel, patient-app companions). This reverses four earlier limits, each narrowed: postnatal care up to discharge with newborn basics only (was "0–40 weeks"); a video *link* on an appointment, no chat (was "no telehealth"); a scoped, read-only, consented family view (was "no family login"); plans, usage and invoices as records with no payment gateway, never gating clinical safety (was D2). Design: `2026-12-03-phases-16-23-design.md`. |

D9, the three OCR uses:
1. **ID documents:** pre-fill identity fields in patient onboarding (web) or her own profile (app).
2. **Previous pregnancy records** (ANC cards, ultrasound reports, discharge slips): pre-fill pregnancy fields in onboarding.
3. **Lab reports uploaded from home:** a doctor-review form with the photo beside it.

### Proposed, then adopted as the builder's call (1 Dec)

The user skipped these questions in round 5 and on 1 Dec delegated them: each is adopted as recommended.

| # | Proposal | Alternative |
|---|---|---|
| P1 | **Alert emails return with quota safeguards** (Phase 7): see the list below this table. | Email every Medium and High alert. |
| P2 | **Git:** one branch plus one pull request per phase; `main` stays deployable. | Commit straight to `main` after each approval. |
| P3 | **Nutrition daily logging** (FatSecret, meal photos, daily score, voice) is a late phase (13). | Leave it out; the weekly AI care plan already gives nutrition advice. |
| P4 | **Email validation = strict standard check:** see the list below this table. | Also merge Gmail dot/`+tag` variants as one person. |
| P5 | **Platform-level bounds come only from the guideline table in code** (read-only to the super admin), not edited from a dashboard. Lower levels edit only the normal min/max. | Super admin edits platform bounds with an audited reason. |
| P6 | **Mobile refresh tokens:** returned in the response body when the client sends `X-Client-Type: mobile`, rotated on every refresh, valid 30 days, revoked if a used token is replayed. | Separate `/api/mobile/...` endpoints. |

P1 safeguards:
- email only for **High** alerts and escalations;
- one email per alert per recipient;
- family members get one email per High alert;
- outside production every email goes to a test inbox;
- an outbox table records every send so the portal can show "email sent / failed".

P4 rules: valid characters only, no dot at the start or end of the local part, no two dots in a row, a real domain with a TLD, at most 254 characters, stored lowercase.

### Calls I made as the builder (minor; listed so the user can check them)

- **The roadmap lives in this one file.** CLAUDE.md's pointer to the missing `../docs/PLAN.md` is changed to point here (Phase 0).
- **Postman:**
  - Portal-specific folders get a prefix in the **web** collection: `Platform Admin — …`, `NGO — …`.
  - Patient-app folders go in the **mobile** collection.
  - Request names use plain verbs (Create / Get / List / Update / Delete …), matching Neuro_RPM.
- **NGO tenancy** is a separate `Ngo` model with its own RLS, not an `Organization.kind` flag. This follows the frontend's NGO design: hospital tables stay fail-closed for NGO sessions, so an NGO user can never match a hospital row.
- **Documents** follow Neuro_RPM's Media module: private object storage, short-lived signed download links, soft delete plus a cleanup command, folders/categories.
- **Hospital review transitions** follow the rules the frontend already encodes and tests (`platformAdminRepository.ts`):
  - a rejected hospital is final and must re-apply;
  - one `platform_admin` role, with no separate reviewer role.
- **Address dataset:** GeoNames first- and second-level administrative areas (licence CC BY 4.0; to be checked in Phase 1), loaded into reference tables.
- **SOS before or without location consent:** pressing SOS shows "this shares your location with responders" and counts as consent for that one case.
- **Glucose** is carried forward the same way as hemoglobin. That is my reading of D20; Phase 3 confirms the window with the user, because glucose changes faster than hemoglobin.

### Scope-document features left out on purpose

So the goal "every feature except billing" is exact:

| Scope item | Why it is out |
|---|---|
| MC-016: OCR auto-approval above 90% | The user's described flow: a person always reviews (D9/D10). |
| MC-014/057: super admin edits alert thresholds | Replaced by hierarchical data bounds (D6), with platform values from guidelines (P5). |
| MC-047/055: platform verifies each doctor | D25 |
| MC-002/064: phone number + SMS-OTP sign-up | Login is email-only by decision (15 Sep; phone login was built, broken and reverted). |
| Family Member login role | Family members get email alerts with an "I am with her" link, not accounts. |
| MC-054: permanent deletion of patient accounts | Records are never deleted (CLAUDE.md). Account closure removes login instead (Phase 13). |
| MC-032/046/051/060-063: fees, subscriptions, grant balance | D2: billing later. |
| MC-034: built-in phone calling, real-time calendar push | The portal shows phone numbers. Web updates by polling; WebSocket/SSE is a Phase 13 option. |

Included that the first draft missed:
- MC-006 sleep and steps from the band (stored and shown; activity feeds the model), Phase 5;
- MC-025 exercise completion logging, Phase 8;
- MC-012 alert history in the patient's app, Phase 7.

---

## 3. What exists today (verified 30 Nov 2026)

Short version; details are in the read-only audits of 30 Nov.

| Area | Today | Gap this roadmap closes |
|---|---|---|
| AI (OpenRouter) | Summary, weekly care plans, reading advice, note enhance | **Local key rejected (HTTP 401) and default model removed from OpenRouter.** All AI falls back or fails (Phase 0). |
| Risk engine | XGBoost, 9 inputs, Africa+Medium→High rule, 0.80 confidence gate, one row per reading | No safety net. It scores the *latest* reading, not the one just saved. No SpO2 or respiratory rate. Hb is not carried forward. (Phase 3) |
| Readings | Staff manual POST only | No device endpoint, no 5-minute windows (Phase 5) |
| Auth | Email+password, JWT; refresh **only** as an HttpOnly cookie | Flutter cannot refresh cleanly. No sessions list. Login throttles are switched off. A suspended hospital keeps refreshing. (Phases 1, 4) |
| Validation | Length limits only | `"..."` passes as a name; phone, address and date are unchecked; some duplicates give 500 errors (Phase 1) |
| Files | Staff photo and licence image in Postgres, **served without login** | Private storage, signed links, documents, OCR (Phases 1, 6) |
| Background work | Celery configured but no Redis or worker on Railway; AI runs inside requests (up to 60 s) on 2 workers | Phase 2 |
| Notifications | One type (join request) for hospital staff; no patient feed; alert emails removed 13 Sep | Phase 7 |
| Super admin | 6 AI-config endpoints; hospital approval only in Django admin | Phase 9 |
| NGO | Nothing in the backend; frontend runs on sample data | Phase 10 |
| Docs | CLAUDE.md says `platform_admin` is empty and omits the `ai` and `care_plans` apps; test counts are stale | Phase 0 |

---

## 4. Rules every phase follows

1. **Design first.** Each phase starts with its own short design doc, the user approves it, then the implementation plan follows. Questions that change what gets built go to the user, never decided "in the air".
2. **Tenancy.** Every new tenant table has an `organization` (or `ngo`) path, RLS fail-closed, and a scoping mixin on every view. Lookups are scoped first and then fetched; another tenant's record is **404, never 403**. Update `scripts/verify_rls.py` to cover the new tables.
3. **Security tests by fault injection.** Every new protection has a test that fails when the protection is removed.
4. **Clinical numbers only from named sources** (WHO, MEOWS/Friedman 2018, ADA, ACOG…), with page/table recorded in code comments and in the design doc. "Not reviewed by an obstetrician" stays stated.
5. **Postman in the same change.**
   - Both collections (`docs/api/MomCare Platform…`, `docs/api/MomCare Mobile…`) are updated with every endpoint.
   - Each request gets a description with: purpose, `Permissions:`, `Required:`/`Optional:` fields, response fields, and error codes.
   - Example bodies use realistic data.
   - Shared requests (Auth, care plan) stay identical in both collections.
6. **Verification before "done":**
   - `uv run pytest`, `ruff`, `mypy` and `lint-imports` all pass;
   - the new endpoints are exercised against a running server;
   - CLAUDE.md is updated for anything it describes.
7. **No PHI in logs**, URLs or third-party calls beyond what the user has approved (OpenRouter already receives summary context).
8. **Commits:** only when the user says so; never a Claude/AI co-author line.

---

## 5. The phases

Every phase below lists:
- **Goal**
- **Includes**
- **Data**: new or changed tables
- **API**: web = Platform collection, mobile = Mobile collection
- **Frontend needs**
- **Done when**
- **Depends on**

The endpoint names are working titles; each phase's design doc fixes them.

---

### Phase 0: Baseline repair (AI back online, Railway check, docs) · S

**Goal:** a known-good starting point. AI works again, we know what is actually deployed, and the docs tell the truth.

**Includes:**

1. **AI back online.**
   - The user puts a new OpenRouter key in `.env` and on Railway as `DJANGO_OPENROUTER_API_KEY`.
   - I test it without printing it.
   - Change the default model to `google/gemini-2.5-flash`.
     - Change it in `config/settings/base.py` (`DJANGO_MOMCARE_AI_SUMMARY_DEFAULT_MODEL` default).
     - Also update the stored `AIProviderConfig.current_model` if it still points at the removed model, through a data migration that only replaces the dead id.
   - Run one real summary, care plan, reading advice and note-enhance call and check the output.
   - Make `health` report "AI provider reachable".
2. **Railway inspection**, after the user runs `railway login`. Record in `DEPLOY.md` what really runs:
   - the services;
   - whether the `escalate_alerts` and `run_ai_sweeps` crons exist;
   - the env variable names (DEPLOY.md says `OPENROUTER_API_KEY`, the code reads `DJANGO_OPENROUTER_API_KEY`);
   - whether an object-storage bucket is configured;
   - the RLS role. (The September notes contradict each other.)
3. **Docs truth pass.**
   - CLAUDE.md: `platform_admin` has endpoints; add the `core/ai` and `modules/pregnancy/care_plans` apps; real test count; the workflow list includes `care_plan_review`/`care_plan_missing`; point "Plan/status" at this file.
   - AGENTS.md: stale counts and deleted models; the co-author rule.
   - Fix the stale Postman info descriptions:
     - "Onboard Staff" is really "Invite Staff";
     - `preset_id` is really `template_id`;
     - readings now live under "Readings & Risk".
   - Add the missing web requests `Get Current Medications` / `Get Current Notes`.
4. **Quick breakages.**
   - `sentry-sdk` is imported by production settings but not installed: add it, or guard the import.
   - CI has no Postgres service: add one so the pytest job can run.
   - **Alert escalation never runs in production** (verified on Railway 1 Dec: the only cron is `ai-sweeps`). Add an `escalate-alerts` Railway cron (`*/1`) now, with the user's OK. Phase 2 later moves it to Celery beat.
   - `refresh_ai_summaries` reports "Refreshed N summaries" even when every AI call fails: make the count honest.

**Verified on Railway, 1 Dec 2026** (project `momcare`, environment `production`):

| Item | State |
|---|---|
| Services | `web` (last deploy 8 Oct = `main`), `Postgres` + volume, `ai-sweeps` cron every 15 min |
| Redis, worker, storage bucket | None |
| OpenRouter key | Rejected (401) |
| Model | `google/gemini-2.5-flash-lite`, stored in the database |
| DB roles | Correct: `momcare_app` for the app, `postgres` for migrations |

**API:** no new endpoints.

**Done when:**
- a fresh local run produces a real AI summary and care plan;
- Railway facts are written in DEPLOY.md;
- CLAUDE.md matches the code;
- the suite is green.

**Depends on:** the new key from the user; Railway login.

---

### Phase 1: Validation and security hardening · M

**Goal:** every write endpoint rejects bad input with a clear field message, and the known holes are closed.

**Includes:**

1. **Shared validators** in `core/common/validators.py`, mirroring the frontend rules exactly (`momcare_web/src/shared/lib/validation.ts`, `vitalLimits.ts`, `docs/backend-request-validation-and-email.md`):
   - **Person names:** letters of any alphabet, space, `-`, `'`, `.`; 2–60 characters; start with a letter; no digits; no doubled punctuation.
   - **City / state / country:** same rule, 2–80 characters.
   - **Organisation / location names:** 2–200 characters; at least one letter; letters, digits and `& . , ' ( ) / -`.
   - **Address lines:** 3–200 characters.
   - **Postal code:** 3–10 characters. **Registration / licence numbers and device serials:** 3–40 characters.
   - **Phone:** 7–15 digits; only digits, spaces, `- ( )` and one leading `+`; not all the same digit; blank becomes NULL.
   - **Email:** proposal P4.
   - **Password:** 8–128 characters, at least one uppercase letter and one digit, plus Django's validators.
   - **Dates:**
     - date of birth not in the future and at most 120 years ago;
     - LMP not in the future and at most 44 weeks ago;
     - `recorded_at` not in the future (with 5 minutes of clock-skew allowance).
   - **Gravida / para:** gravida 1–20, para 0–20, para ≤ gravida.
   - **Vitals (plausibility, not alarm levels):** one table shared by serializers and exposed to clients.
     - Today's backend and frontend limits differ (for example systolic 40–300 vs 50–300). One table is chosen in the design doc.
2. **Apply the validators to every write serializer:**
   - hospital registration, patient self-registration, my-profile;
   - staff invite and update, secondary providers;
   - patient onboarding and PATCH (incl. national_id blank→NULL on PATCH);
   - organisation, locations, devices;
   - tags, labels, templates;
   - readings.
3. **Fix the 500 errors:**
   - duplicate phone at patient registration;
   - MRN / employee-id uniqueness checks that run under RLS;
   - IntegrityError mapped to a 400/409 with a message.
4. **Auth hardening:**
   - turn on `ScopedRateThrottle` (the `auth_sensitive` scope exists but does nothing today) for login, register, OTP verify/resend, forgot/reset password, plus a per-email login limit;
   - check organisation status on **refresh and per request** (cached), so a suspended hospital is locked out at once;
   - staff and secondary-provider endpoints require `IsHospitalStaff` (an onboarded patient can currently read the staff list);
   - **Resend Staff Invite** endpoint; `email_sent` in the staff-create response;
   - the invite link lifetime matches the email text (a separate timeout, for example 72 h).
5. **Private files:**
   - replace the public `/media/db/<name>` with an authenticated, scope-checked file link (a short-lived signed URL);
   - existing staff photos and licence images keep working through it.
6. **PHI out of logs:** request logs stop printing query strings such as `?search=`.
7. **Audit log coverage:**
   - add care-plans, monitoring notes/sessions, patient statuses, patient requests, `my-*` and risk review routes;
   - write the row inside the tenant context so RLS accepts it.
8. **Structured global addresses (D23):**
   - add `country_code` (ISO 3166-1), `admin1` and `admin2` (district) reference fields to the shared address mixin (patients, profiles, organisations, locations), keeping the free-text lines;
   - load reference tables from the GeoNames admin-area files;
   - provide search endpoints for the pickers;
   - migrate existing free-text country names to codes, and list anything that does not match;
   - `region_for_country()` stops being a case-sensitive name lookup and becomes a code lookup.

**API:**
- Web: `Staff → Resend Staff Invite`.
- Both collections: `Meta → Get Validation Rules` (`GET /api/meta/validation-rules/`, the single source of rules for web and Flutter). Every affected request's description lists its rules.
- Both collections: `Meta → List Countries`, `List Admin Areas` (`?country=&level=&search=`).

**Frontend needs:** read the rules endpoint, or keep the mirrored copy; show `email_sent`.

**Done when:**
- every rule has a fault-injection test, and `first_name: "123"` gives 400;
- a suspended hospital's refresh fails;
- a patient gets 404 on `/api/staff/`;
- `/media/db/…` without a valid link gives 401/404.

**Depends on:** Phase 0.

---

### Phase 2: Background jobs and request-path cleanup · M

**Goal:** no slow work inside web requests; the system scales horizontally.

**Includes:**

1. **Railway:** a Redis service, one **worker** service (Celery: queues `default`, `ai`, `email`) and **beat** for schedules. DEPLOY.md is updated. The OCR worker comes in Phase 6.
2. **Move out of the request path:**
   - AI summary generation, **debounced**: regenerated when the final risk level changes or once per day, and coalesced per patient; not on every reading;
   - care-plan generation;
   - all emails (OTP, reset, invite);
   - reading advice.
3. **Schedules in beat:**
   - `escalate_alerts` every minute (with `bypass_rls`, plus a heartbeat the health check can read);
   - AI and care-plan sweeps;
   - `flushexpiredtokens` daily.
4. **Signals fire on create only.** Today, review saves re-trigger AI and care plans.
5. **Database:** Django's built-in connection pool, `CONN_HEALTH_CHECKS`, and the Redis cache (replacing the DB cache) for throttles.
6. **Query fixes:**
   - real DB pagination for alerts and the worklist (today they paginate in memory);
   - remove the N+1 queries found in the audit;
   - paginate the unpaginated lists;
   - a trigram index for patient search.
7. **Health check** reports DB, Redis, worker heartbeat, beat heartbeat and AI provider.

**Data:** none clinical.

**API:** the response shapes stay the same. Postman descriptions say where an action is now asynchronous (for example "summary refreshes in the background").

**Done when:**
- a test proves no OpenRouter call happens inside the reading POST;
- a reading POST takes under 300 ms at the 95th percentile locally;
- a first load-test baseline (Locust) is saved.

**Depends on:** Phases 0–1.

---

### Phase 3: Data bounds, clinical safety net and steady alerts (risk engine v2) · L

**Goal:** the paper's safety net, adapted to the platform's three levels and to per-patient ranges, runs beside the model. Final risk = the higher of the two. Every High names the reading behind it.

**Includes:**

1. **Source check first.**
   - Re-open the guideline documents in `E:\AIR UNIVERSITY\RESEARCH\Sir Jalal Ahmed\Momcare` (WHO 2017/2020/2024, MEOWS/Friedman 2018 Table 1, ADA 2026, WHO 2013 GDM) and confirm every number and every **side** (low and high) of every vital.
   - Where a source gives no line for a side (for example a diastolic lower limit), find an authoritative one or write "no published line" and handle that side as described in the design doc.
   - The user sees this table before any code.
   - Starting point: the finalised v5 design. See the threshold table and source notes below this list.
2. **Metrics and readings.**
   - Add `spo2` and `respiratory_rate` to readings, and `glucose_context` (fasting / random / post-meal / unknown).
   - Temperature stays in °F in storage. It is converted to °C for the MEOWS lines.
3. **Data bounds (hierarchy, decision D6).**
   - Each **organisation / location / patient** can set a **normal min and max** per metric (Neuro_RPM style).
   - The **platform** level is the guideline table in code (proposal P5).
   - Resolution order for each metric: patient → location → organisation → platform. The API always returns the *effective* bounds with the level they came from (`is_custom`, as in Neuro_RPM).
4. **Medium and High are derived automatically:**
   - Low = inside the effective normal range;
   - Medium = outside it but inside the guideline's severe lines;
   - High = past the severe lines.
   - Severe lines come only from the platform table. A custom normal range must sit inside them; the validation rejects anything else.
   - The source check (step 1) confirms this derivation against WHO/ACOG practice before it is coded. If the sources point another way, the design doc brings it back to the user.
5. **Who edits:**
   - organisation bounds: hospital admin;
   - location bounds: hospital admin or that location's manager;
   - patient bounds: any clinical staff (provider, nurse, care manager) or hospital admin.
   - Every change is kept in an append-only history (who, when, old → new, reason).
   - Patient onboarding may include bounds.
6. **Safety-net function:**
   - pure and framework-free (in `momcare_model/safety_net.py` next to `predict()`);
   - takes the reading, the gestational age (for the Hb trimester rule) and the effective bounds;
   - returns a level per metric, the overall level (one High or two+ Medium = High; one Medium = Medium; else Low), the reasons (`metric`, `value`, `unit`, `band`, `rule`, `source`), and which metrics were checked or missing.
7. **Fusion:**
   - `final_risk_level` = max(model level after the existing Africa+Medium rule, safety-net level);
   - store `safety_net_level`, `safety_net_reasons`, `final_source` (model / safety net / both), `bounds_snapshot` and `completeness`;
   - the model confidence gate (0.80) stays as is and never changes the final level.
   - "Incomplete" from the paper becomes `completeness = partial` plus the list of missing metrics. A missing value never makes a reading look Low.
8. **Engine fixes and inputs (D20):**
   - score **the reading just saved** (today it scores the latest by time, so backdated and out-of-order readings get no row of their own);
   - carry the latest verified **Hb and glucose** forward until the next test (D7/D20), for both the model and the net, and record which values were used and when they were measured;
   - **age comes from the patient's date of birth** (today it is typed into each reading).
   - **Onboarding** now requires date of birth, a first-visit hemoglobin and a first-visit glucose with its context. These become the first carried-forward values.
   - Readings accept stress and activity scores as **band-supplied** values (`source = device`).
9. **Alerts:**
   - High alerts at once (existing 5/15-min escalation);
   - Medium alerts with the existing 60/180-min escalation. My call, because the user said "use your own mind". The flag-rate measurement (step 11) is shown to the user before this goes live.
   - Alert events name the triggering reading and rule.
   - **Steady alerts (D17):**
     - a vitals alert closes as "recovered" only after the final risk stays Low for a sustained period (length set in the design, for example 30 minutes or 6 consecutive windows), or when a clinician resolves it;
     - a reading whose `recorded_at` is older than the alert's latest trigger can never close it;
     - the risk-review queue lists only assessments where the final level **changed**, while all rows are still stored;
     - the "Unseen Readings" care activity is redefined in the same way.
   - **Alert sources (D19):**
     - `Alert` gains `source` (vitals / symptom / lab / sos);
     - `assessment` becomes optional for non-vitals sources;
     - one live alert per pregnancy **per source**;
     - symptom and SOS alerts close only by clinician action;
     - these sources never change the risk level.
10. **48-hour watch (MC-013):**
    - when a clinician resolves an alert, the pregnancy enters a 48-hour watch;
    - during it, any safety-net breach raises a **High** alert at once, notifying tiers 1 and 2 together;
    - the watch ends automatically.
11. **Measure before switching on:** run the net over the model's 1,052-row test set and the train set, and report the share of Low, Medium and High. (A September rule engine was rejected for flagging about 85% of readings.)
12. **Docs:** CLAUDE.md's "one producer (the model)" and "no rules engine" lines change to describe model plus safety net.

**Starting threshold table** (v5 design, to be re-verified in step 1):

| Vital | High (low side) | Medium (low side) | Low (normal) | Medium (high side) | High (high side) |
|---|---|---|---|---|---|
| Systolic BP (mmHg) | < 90 | 90–99 | 100–139 | 140–159 | ≥ 160 |
| Diastolic BP (mmHg) | (to source) | (to source) | < 90 | 90–109 | ≥ 110 |
| Heart rate (/min) | < 40 | 40–49 | 50–100 | 101–120 | > 120 |
| Respiratory rate (/min) | < 10 | — | 10–20 | 21–30 | > 30 |
| Temperature (°C) | < 35 | 35–35.9 | 36–38 | — | > 38 |
| SpO2 (%) | < 95 | — | ≥ 95 | — | — |
| Hemoglobin (g/dL) | < 7.0 | 7.0–10.9 (T2: 7.0–10.4) | ≥ 11.0 (T2 ≥ 10.5) | — | — |
| Glucose (mg/dL) | < 54 | 54–69 | fasting 70–91 | fasting 92–125 | fasting ≥ 126 |

Source notes for the table:
- Blood pressure, hemoglobin and glucose follow WHO.
- Heart rate, respiratory rate, temperature and SpO2 follow MEOWS (Friedman 2018).
- Low glucose follows ADA.
- For glucose, the high-side rules apply only to fasting tests.

**Data:**
- `DataBound` (org XOR location XOR patient, metric, normal_min, normal_max, is_custom) and `DataBoundChange` (history).
- New VitalReading columns.
- New RiskAssessment columns.
- `Pregnancy.watch_until`.

**API:**
- Web: new folder `Data Bounds`:
  - List Effective Data Bounds (`?patient=` / `?location=`)
  - Update Organization Data Bounds
  - Update Location Data Bounds
  - Update Patient Data Bounds
  - List Data Bound History
- Web, `Readings & Risk`: the new reading fields and the new risk fields; `Get Safety Net Reference` (`GET /api/meta/safety-thresholds/`, the platform table with sources).
- Mobile: `Get My Risk` returns the final level, a plain-language reason ("blood pressure is high") and `contact_care_team`. Raw rule data stays staff-side.

**Frontend needs:**
- Web: a bounds editor on the governance page (org/location) and on the patient Pregnancy tab; the risk view shows model vs net vs final and the reasons; a "watch" badge.
- App: a reason line on the risk card.

**Done when:**
- table-driven tests cover every band edge on both sides;
- the hierarchy resolution and history are tested;
- the fusion cases are tested (model Low + net High = High, and the reverse);
- out-of-order readings each get their own row;
- the flag-rate report has been shown to the user.

**Depends on:** Phases 0–2.

---

### Phase 4: Mobile app foundations: authentication, sessions, consents · M

**Goal:**
- the Flutter app signs in once and stays signed in safely, without browser cookies;
- every data-sharing feature has a recorded, per-purpose consent (D22).

**Includes:**

1. **Mobile token mode** (proposal P6), triggered by the header `X-Client-Type: mobile`:
   - Login and Verify Email return `{access, refresh, user}` in the body and set no cookie;
   - Refresh takes `{"refresh": …}` in the body and returns a new rotated pair;
   - Logout takes `{"refresh": …}`.
   - The web cookie flow is unchanged. The header changes only how tokens are delivered, never what the account may do.
2. **Sessions:**
   - every refresh-token family is a session (device name, platform, app version, created, last used);
   - list and revoke a session; "sign out everywhere";
   - **replay detection**: an already-used refresh token revokes its whole session (RFC 9700 §4.14.2);
   - a password change or reset revokes every session (already true for web).
3. **Mobile links:**
   - password-reset and email-verification messages for patients open the app (a configurable app link such as `momcare://reset-password?...` or a universal link) instead of the web page;
   - the staff invite keeps the web link.
4. **App support:**
   - `GET /api/app/config/` (minimum supported app version, feature switches);
   - the language preference (en/ur) on `/auth/me/`.
5. **Postman:** the Mobile Auth folder is rewritten for body tokens. Its test scripts save `access_token` and `refresh_token`.
6. **Consents (D22):**
   - one record per patient per purpose: `family_alerts`, `ngo_band_programme`, `emergency_location`, `document_storage`;
   - each has a granted or withdrawn state, a time, who recorded it (the patient in the app, or staff at onboarding), and the text version shown;
   - a shared `has_consent(patient, purpose)` check, which Phases 6, 7 and 10 call before acting;
   - the existing `consent_date` stays as the general enrolment consent.

**Data:**
- `AuthSession` (user, client type, device info, family id, timestamps, revoked_at).
- `PatientConsent`.

**API:**
- Mobile:
  - `Auth`: Login / Refresh / Logout in mobile mode;
  - `My Sessions`: List My Sessions, Revoke Session, Revoke All Sessions;
  - `App`: Get App Config;
  - `My Consents`: List My Consents, Update My Consent.
- Web: the same session endpoints for staff; `Patients → List Patient Consents`, `Record Patient Consent` (at onboarding).

**Frontend needs:**
- Flutter stores tokens in `flutter_secure_storage` and refreshes once on a 401.
- Web: an optional "active sessions" panel in settings.

**Done when:**
- a replayed refresh token kills the session (test);
- the cookie flow is untouched (existing tests pass);
- both collections are updated.

**Depends on:** Phase 1.

---

### Phase 5: Device data ingestion with 5-minute windows (simulator) · L

**Goal:** band data reaches the risk engine exactly as the paper describes: one median per vital per 300-second window, from a simulator now and from the real band in Phase 15.

**Includes:**

1. **Approved device models:**
   - a catalogue maintained by the super admin (manufacturer, model, vitals supported, clinically validated yes/no, notes);
   - a device whose model is not approved can pair, but readings carry an `unverified_device` flag and the app shows a warning (MC-005).
2. **Pairing:**
   - **enrolment required (D18):** only a patient with an active hospital pregnancy can pair a band or upload data;
   - **one owner per band:** the hospital (today) or an NGO (added in Phase 10A). The ownership model and its RLS are designed here, so Phase 10A only fills in the NGO side;
   - the hospital assigns a band to the pregnancy (exists today);
   - the app **claims** it with the serial number (`POST /api/my-device/pair/`);
   - one active device per pregnancy;
   - unpair and replace flows;
   - device statuses: faulty, lost and returned can now be set through the API.
3. **Ingestion endpoint:**
   - `POST /api/my-device/windows/` takes a batch (up to 12 windows = 1 hour; gzip accepted) of `{window_start, samples: {heart_rate: [300 values or null], spo2: […], temperature: […], respiratory_rate: […]}, bp: [{systolic, diastolic, measured_at}]}`.
   - **Per-second vitals:** drop values outside the plausibility range. If at least 150 of the 300 slots are usable, take the **median**; otherwise the vital is empty for that window and the reading records `window_quality`.
   - **Blood pressure** is a spot measurement, not a per-second stream: the last valid pair in the window is used.
   - **Stress and activity scores** (D20) come from the band per window (latest value in the window). The design doc fixes how the band's raw measures map to the model's 0–10 scales, and the simulator uses the same mapping.
   - **Steps and sleep** (MC-006) are stored per window/night for display; they are not risk inputs.
   - One `VitalReading(source=device, window_start, window_end, sample_counts)` per window.
   - **Idempotent** on (device, window_start). A repeated upload returns the stored result, so offline buffering and retries are safe.
   - Each window is scored on its own by the Phase 3 engine, including late or out-of-order windows.
4. **Device status:**
   - `POST /api/my-device/status/` (battery %, firmware, connected);
   - battery below 20% → in-app notice to the patient;
   - no data for more than 4 hours → notice to the patient and the care team, and to the NGO coordinator once Phase 10 exists (MC-007).
5. **Simulator:**
   - a management command plus a small script (`scripts/band_simulator.py`) that logs in as a test patient, pairs a band and streams windows;
   - scenarios: normal, gradual hypertension, sensor dropout, offline buffering, out-of-order upload.
6. **Data volume guard:**
   - at 288 windows a day per patient, readings and assessments grow fast;
   - the AI summary is already debounced (Phase 2);
   - Phase 13 adds monthly partitioning;
   - the design doc estimates rows per day and storage per 10,000 patients.

**Data:**
- `DeviceModel`.
- Device gains: model, last_seen_at, battery_pct, firmware, connection status.
- VitalReading gains: window_start/end, sample_counts, window_quality, unverified_device.

**API:**
- Mobile: `My Device` folder: Pair Device, Get My Device, Upload Device Windows, Send Device Status, Unpair Device.
- Web, `Devices`: Get Device, Update Device, Mark Device Faulty/Lost, Get Device Data Coverage (reading days per month).
- `Platform Admin — Device Models`: CRUD.

**Frontend needs:**
- App: pairing screen, band status card, unverified-device warning.
- Web: device detail with last sync, battery and coverage.

**Done when:**
- the window-rule tests reproduce the paper's example (median 84 vs mean 92.5);
- an idempotent replay creates no duplicate;
- the simulator drives a High alert end to end;
- the load test covers 1,000 simulated bands.

**Depends on:** Phases 3–4.

---

### Phase 6: Documents, media and EasyOCR (form pre-fill and lab review) · L

**Goal:** documents are uploaded once and read by EasyOCR, so staff and patients type less. A clinician always confirms before anything is saved.

**Includes:**

1. **Media module**, modelled on Neuro_RPM's `core/media`:
   - **Storage:** files in a private bucket (Oracle Object Storage, S3-compatible, already supported by production settings; confirmed in Phase 0), or local disk in development.
   - **Metadata:** each asset records category/folder, patient, location (denormalised for scoping), uploader, mime type, size and a SHA-256 hash.
   - **Access:**
     - downloads only through **short-lived signed links** (for example 5 minutes) issued after a scope check;
     - every view or download is written to the audit log.
   - **Lifecycle:** replace and soft delete, plus a cleanup command.
   - **Upload checks:**
     - type is checked by magic bytes;
     - limits: images up to 10 MB, PDFs up to 10 pages;
     - EXIF data is stripped.
2. **OCR worker:**
   - a separate Railway service on its own `ocr` queue with EasyOCR (CPU) and the PDF→image step;
   - **spike first:** confirm EasyOCR and PyTorch install and run on the project's Python version (3.14). If not, the OCR worker runs as a small separate service on a supported Python version, called through the queue.
   - Languages: English, plus Urdu where it helps (ID cards). Measured in the spike.
3. **Extraction jobs:**
   - Upload with a `purpose`. The API returns **202 + job id** at once.
   - The client polls the job every 1–2 s until `ready` or `failed`. Typical wait is 5–20 s (decision D10).
   - The job returns **fields mapped to the target form's keys**. Each field has: value, confidence (from EasyOCR word confidence × parsing certainty), page and box (so the UI can highlight the spot on the image), and a "needs attention" flag below a set confidence.
4. **The three uses (decision D9):**
   - **ID document → identity pre-fill:**
     - targets: the web onboarding form (first/last name, date of birth, national ID / CNIC 5-7-1 pattern, address, phone) or the patient's own `my-profile` form in the app;
     - the form is filled but **not saved**; the user edits and presses Save;
     - on save, the document is attached to the patient. Unattached uploads expire after 24 h.
   - **Previous pregnancy record → pregnancy pre-fill (onboarding):** LMP, EDD (with `edd_source` = ultrasound where the report says so), gravida/para, risk-factor yes/no fields, blood group, a recent Hb. Same "fill, don't save" rule.
   - **Lab report from home → doctor review:**
     1. The patient uploads from the app.
     2. A **lab review** appears for her care team: an in-app notice, a pending count in the dashboard KPIs, and a `?workflow=lab_review` filter on the patient list, following the existing query-param convention.
     3. The clinician opens it and sees **the photo beside the extracted fields**.
     4. The clinician corrects values and presses **Verify**.
     5. Verify writes `LabResult` rows (analyte, value, unit, reference range, collected date, source document, verified by). Hb and glucose also create a `VitalReading(source=lab_report, recorded_at=collection date)`, which re-scores risk and updates the carried-forward Hb.
     6. **Reject** needs a reason, and the patient is told.
     7. Staff can also upload a lab report on the web for a patient (same review screen; they may verify it straight away).
5. **Field dictionaries:**
   - per document type, analyte names and synonyms (Hb / HGB / Haemoglobin, FBS / RBS / fasting / random glucose, ferritin, platelets…), units with conversion (for example g/L → g/dL), and day-first date parsing;
   - kept in one tested module;
   - the design doc lists the first set of analytes.
6. **Accuracy honesty:**
   - measure field-level accuracy on a small set of real-looking sample documents (redacted or synthetic);
   - report it to the user;
   - never claim more.

7. **Consent:**
   - storing a patient's document needs `document_storage` consent (D22);
   - pre-fill extraction during onboarding runs, but the file is kept only if consent is recorded on save; otherwise it is deleted after extraction.
8. **Units for any country (D23):** parsers accept mmol/L and g/L and convert to the platform units, keeping the original value and unit.

**Data:** `MediaAsset`, `DocumentExtraction`, `LabReview`, `LabResult`. All are tenant-scoped with RLS, except the patient's own pre-hospital uploads, which are user-owned like `PatientProfile`.

**API:**
- Web:
  - `Documents`: Upload Patient Document, List Patient Documents, Get Document, Get Document File Link, Delete Document.
  - `Document Extraction`: Create Extraction — Onboarding Pre-fill, Create Extraction — Pregnancy Pre-fill, Get Extraction.
  - `Lab Reviews`: List Lab Reviews, Get Lab Review, Update Lab Review Fields, Verify Lab Review, Reject Lab Review.
  - `Lab Results`: List Lab Results, Get Lab Trend (`?analyte=hemoglobin`).
- Mobile:
  - `My Documents`: Upload Lab Report, List My Documents, Get My Document, Get My Document File Link.
  - `My Profile`: Create Extraction - ID Document, Get Extraction.
  - `My Lab Results`: List My Lab Results, Get My Lab Trend.

**Frontend needs:**
- Web: an "upload to fill" button on onboarding steps 1 and 2; the lab review queue with an image viewer, a field form and highlight boxes; a lab timeline tab.
- App: camera or gallery upload, an extraction wait screen, "My lab results".

**Done when:**
- uploads are private (a test proves the signed link expires and another tenant gets 404);
- each of the three flows works end to end against the OCR worker;
- verifying a lab review re-scores risk;
- the accuracy report has been shown.

**Depends on:** Phases 1, 2, 3.

---

### Phase 7: Notifications and email alerts (incl. family) · M

**Goal:** the right person hears about the right event, in the portal and the app, and by email for critical alerts (decision D12).

**Includes:**

1. **One notification model for everyone:**
   - recipients can be staff, a patient, or NGO users (later);
   - each notification has a type, a short message, a deep-link target, read/unread and created time;
   - existing join-request notices move onto it.
   - **Producers:** alert raised / worsened / escalated (staff), lab review pending or verified/rejected, document ready, band battery or offline, care plan ready, appointment and medication reminders (Phase 8).
2. **Feeds:**
   - staff: `GET /api/notifications/`, mark read, mark all read, unread count;
   - patient: the same in `my-notifications`.
3. **Emergency contacts:**
   - several per patient, at least one required (MC-003), each with name, relation, phone and email;
   - this replaces the single `emergency_contact_*` fields, with a migration copying existing data.
4. **Alert email** (decision D12, safeguards from proposal P1):
   - High alerts and escalations email the tier's staff;
   - family contacts get one email per High alert: who, which reading, "please contact her or her care team", the doctor's phone number, and a one-time **"I am with her"** link that needs no login and writes an alert event;
   - an **email outbox** table records every send (sent / failed / skipped by cooldown) and is visible on the alert;
   - outside production all emails go to a test inbox.
   - Before coding: re-read commit `da94b70` and confirm the Resend plan and quota with the user.
5. **Preferences:** staff can mute non-critical emails. Critical alert emails cannot be muted.
   - Family emails go out only with `family_alerts` consent (D22).
   - Escalation runs 24/7 on the existing ladder (D21).
6. **Alert history in the app (MC-012):** the patient sees her own alerts (time, reason in plain words, status), never staff-internal notes.
7. **A seam for later:** a channel interface so Firebase push and SMS can be added without changing producers.

**Data:** `Notification` (generalised), `EmergencyContact`, `EmailOutbox`, `NotificationPreference`.

**API:**
- Web: `Notifications`: List Notifications, Get Unread Count, Mark Notification Read, Mark All Read, Update My Notification Preferences.
- Web: `Patients → List/Create/Update/Delete Emergency Contact`.
- Mobile: `My Notifications`; `My Emergency Contacts`.
- Public: `Acknowledge Presence` (the family link).

**Frontend needs:** bell icons with a feed in the web portal and the app; an emergency-contacts editor; alert detail showing email status and family acknowledgement.

**Done when:**
- the cooldown and test-inbox safeguards are tested;
- the family link works once and expires;
- no PHI beyond the agreed text is in emails.

**Depends on:** Phases 2–3.

---

### Phase 8: Clinical workflows: symptoms, medicines, appointments, instructions · L

**Goal:** the day-to-day doctor and patient features from the scope documents (MC-026…MC-035, MC-041…MC-045).

**Includes:**

1. **Symptom / danger-sign reports (MC-026):**
   - the app's "How are you feeling?" list of danger signs (en/ur labels), with the list taken from WHO antenatal danger-sign guidance (source checked in this phase's design);
   - a report is stored with the vitals at that moment and appears in the patient's feed;
   - severe signs raise a **symptom-source alert** (D19) that names the symptom and is closed only by a clinician;
   - symptoms **do not change the risk level**.
2. **Medicine adherence (MC-027/028):**
   - care-plan medicines get a daily schedule (times per day);
   - the patient confirms each dose in the app;
   - 3 missed days in a row → flag, notification and a new care activity `?care_activity=medication_missed`;
   - a compliance timeline (green taken / red missed) for staff.
3. **Appointments (MC-029…031, MC-045):**
   - staff availability slots per location;
   - patient booking, rescheduling and cancelling;
   - staff calendar (day/week/month), today's list;
   - reminders 24 h before (email + in-app);
   - no-show marking → care activity flag;
   - appointment types (ANC visit, lab, ultrasound, review);
   - no fees (billing deferred).
4. **Doctor instructions to the patient (MC-033/035):**
   - one-way instructions (care advice, medicine reminders, diet notes) with a history;
   - **no patient replies**, matching the earlier decision: urgent matters go through readings and alerts.
5. **Patient app home (MC-036):** one call returns:
   - latest vitals with status labels;
   - current risk and reason;
   - band status;
   - today's tasks (medicines, appointments, pending lab reviews);
   - unread notifications.
6. **Clinical profile completeness (MC-004):** a flag on the patient and the app home ("visit your doctor to complete your profile") until the doctor has entered the baseline.
7. **Exercise completion (MC-025):** the patient marks care-plan exercise items done each day; staff see the history beside the plan.
8. **Weekly pregnancy tips (MC-036/011):**
   - short tips by gestational week in en/ur, from sourced content (WHO / NHS pregnancy guidance, verified in the design);
   - served to the app.

**Data:** `SymptomReport`, `MedicationSchedule`, `MedicationDose`, `AvailabilitySlot`, `Appointment`, `PatientInstruction`, `ExerciseLog`, `PregnancyTip`.

**API:**
- Web:
  - `Symptom Reports`;
  - `Medication Adherence` (Get Compliance Timeline);
  - `Appointments` (Availability: List/Create/Update/Delete Slot; List Appointments; Get / Update / Cancel Appointment; Mark No-Show);
  - `Patient Instructions` (Create / List).
- Mobile:
  - `My Symptoms` (Create Symptom Report, List My Symptom Reports);
  - `My Medicines` (List Today's Doses, Confirm Dose);
  - `My Appointments` (List Available Slots, Book, Reschedule, Cancel, List My Appointments);
  - `My Instructions`;
  - `Home` (Get My Home);
  - `Tips` (Get This Week's Tips).

**Frontend needs:** web calendar, symptom feed, compliance timeline, instruction composer; app home, symptom screen, medicine checklist, appointment booking.

**Done when:** every flow is tested (incl. tenancy and patient-only access); the danger-sign sources are recorded; both collections are updated.

**Depends on:** Phases 3, 7.

---

### Phase 9: Super-admin console · L

**Goal:** the `/platform` console in the frontend runs on real data. The frontend's contract (`super-admin-dashboard-plan.md` §4) is followed exactly.

**Includes:**

1. **Hospital review:**
   - list (status, search, ordering), detail, approve / reject / suspend / reactivate;
   - transition rules: pending → approved | rejected; approved → suspended; suspended → approved; rejected → approved only by an explicit re-review;
   - a reason is required for reject and suspend;
   - an append-only decision history;
   - emails on every real change (including suspension);
   - the default location is created on approval.
2. **Hospital licence image upload:** at registration and on the organisation profile, private (Phase 6 storage), viewable by the super admin.
3. **Deactivation requests:** list, approve, dismiss.
4. **Organisations directory and activity log** (all platform decisions).
5. **Overview metrics:**
   - hospitals and NGOs by status;
   - growth by month;
   - active patients, readings today, alerts today;
   - **aggregates only, never patient data.**
6. **User governance:**
   - search accounts across tenants (identity fields only);
   - suspend / reactivate an account, force a password reset, revoke sessions (Phase 4).
7. **Device models** (from Phase 5) and **safety-net reference** (the read-only platform bounds table with sources, from Phase 3).
8. **AI settings** (exist today) and **system health**: DB, Redis, queue depths, worker/beat heartbeats, OCR worker, AI provider, recent error count.
9. **Platform admin security:** TOTP two-factor sign-in for platform admins (recommended; confirm in the design); platform-admin actions in their own audit log.
10. **NGO application review hooks** (filled in by Phase 10A).

**Data:** `OrganizationDecision` (history); a platform audit trail; a `TOTPDevice` (if confirmed).

**API, web** (one folder per area):
- `Platform Admin — Overview`
- `— Hospitals`
- `— Deactivation Requests`
- `— Organizations`
- `— Activity`
- `— Users`
- `— Device Models`
- `— Safety Net Reference`
- `— System Health`
- `— AI Config` (existing)

**Frontend needs:** replace `platformAdminRepository.ts` sample data with these calls; build the Deactivation Requests and Settings screens.

**Done when:**
- every transition and reason rule is tested;
- other roles get 403/404;
- one email is sent per real change;
- no endpoint returns patient clinical data.

**Depends on:** Phases 1, 4, 6.

---

### Phase 10A: NGO portal, part 1: onboarding, members, bands, applications · L

**Goal:** NGOs register, are verified, and run their band programme on the real API. This follows `momcare_web/docs/ngo-portal-design.md`.

**Includes:**

1. **NGO tenant:**
   - a separate `Ngo` model with its own RLS (`app.current_ngo_id`) and the roles `ngo_admin` and `ngo_coordinator` (decision D14);
   - NGO users sign in through the same login; the portal is picked by role.
   - **Hard data rule:** an NGO never sees vitals, risk, obstetric history, notes or hospital patient lists.
2. **NGO application (public, multipart):**
   - organisation details, registration and legal fields, representative (name, CNIC, designation), service areas, required documents (registration certificate, authorisation letter) plus optional ones;
   - statuses: pending → under_review → verified | rejected; verified ↔ suspended;
   - per-document verify/reject with a reason, and "request more information";
   - approval needs both required documents verified;
   - the badge reads **"Verified by MomCare"**, never "Government verified";
   - the review screens live in the super-admin console (Phase 9).
3. **Members:** the NGO admin invites coordinators (passwordless invite, like staff); deactivate / reactivate.
4. **Service areas:** country → province → district list per NGO; used for routing (D15) and the zone map.
5. **Band inventory:**
   - NGO-owned bands, added in batches;
   - statuses: in stock, on loan, needs attention, recalled, returned, retired;
   - an event log per band;
   - loans to a mother (her user account) or to a hospital, with subsidy level (full / partial / standard: tracking only, no money), loan date, return and recall;
   - live status from Phase 5 (battery, last sync, offline over 4 h → coordinator task).
6. **Band applications:**
   - from the mother's app ("Apply for a band"), allowed **before** hospital enrolment (D18), or from a hospital;
   - the NGO sees her name, area and band only with `ngo_band_programme` consent (D22), which the application form asks for;
   - the band starts sending data only once she is enrolled at a hospital;
   - approve / reject / allocate a band;
   - eligibility notes.
7. **Field follow-up tasks** (my recommendation, the Community Health Toolkit pattern): offline bands, repeated low battery and returns due become tasks for coordinators with due dates.

**Data:** `Ngo`, `NgoMember` (via `User.ngo`), `NgoApplication` + `NgoDocument`, `ServiceArea`, `BandLoan`, `BandEvent`, `BandApplication`, `NgoTask`. Device ownership gains an `owner_ngo`, in addition to today's hospital owner.

**API:**
- Web, public: `NGO Applications` (Submit NGO Application).
- Web, `Platform Admin — NGO Applications`: List, Get, Start Review, Approve, Reject, Suspend, Reactivate, Verify Document, Reject Document, Request More Info, Get Document File Link.
- Web, NGO portal: `NGO — Dashboard`, `NGO — Members`, `NGO — Service Areas`, `NGO — Bands`, `NGO — Band Applications`, `NGO — Tasks`.
- Mobile: `Bands` (Apply for a Band, List My Band Applications).

**Frontend needs:** replace `ngoRepository.ts`, `ngoAuth.ts` and `registerNgo.ts` with real calls.

**Done when:**
- RLS tests prove an NGO session reads zero hospital rows;
- every status transition is tested;
- document files are private.

**Depends on:** Phases 1, 4, 5, 6, 9.

---

### Phase 10B: NGO portal, part 2: emergencies, ambulances, camps, programmes, reports · L

**Includes:**

1. **Ambulances and crews:** fleet records (vehicle, capacity, status available / busy / off), crew contacts.
2. **Emergency cases:**
   - **Triggers:**
     - the mother's **SOS** in the app (with her phone's location), allowed before enrolment (D18):
       - pressing SOS confirms location sharing for that case (D22);
       - if she has a hospital, it also raises an SOS-source alert there (D19);
     - a **clinician request** from an alert.
     - A top-tier alert may *suggest* a request, but a human always confirms: no automatic dispatch.
   - **Routing (D15):**
     - every verified NGO whose service area covers her district sees the request;
     - the **first to accept** owns it and the others' view closes;
     - after N minutes with no acceptance, the hospital is told to arrange transport.
   - **Lifecycle:** requested → accepted → dispatched → en route → arrived → handed to hospital → closed, with an event log and response-time metrics.
   - **Time-limited access grant:** while the case is open, the owning NGO sees only location, callback number, coarse severity and destination hospital. Access ends when the case closes.
3. **Health camps (MC-052):**
   - schedule, location, date/time, assigned coordinators, resources, expected and actual attendance;
   - mothers can see nearby camps in the app.
4. **Programmes and beneficiaries:**
   - named funded programmes with targets;
   - beneficiaries are mothers enrolled through the NGO (name, area, eligibility, band held — no clinical data).
5. **Reports:**
   - de-identified aggregates: bands deployed / available / faulty, offline rate, applications, camps and attendance, emergencies and response times;
   - CSV export.
6. **Coordination notes:** case-linked notes between the NGO and the hospital about one emergency or band loan. Not a general chat.
7. **NGO settings:** profile, members, notification preferences.

**Data:** `Ambulance`, `EmergencyCase`, `EmergencyEvent`, `EmergencyAccessGrant`, `HealthCamp`, `Programme`, `Beneficiary`, `CoordinationNote`.

**API:**
- Web: `NGO — Emergencies`, `NGO — Ambulances`, `NGO — Health Camps`, `NGO — Programmes`, `NGO — Beneficiaries`, `NGO — Reports`, `NGO — Settings`.
- Web, hospital side: `Emergencies` (Request Ambulance for Patient, Get Emergency Case).
- Mobile: `Emergency` (Send SOS, Get My Emergency), `Health Camps` (List Nearby Camps).

**Done when:**
- the access grant expires on close (test);
- first-accept wins under concurrency (test);
- reports contain no patient identifiers.

**Depends on:** Phases 7, 10A.

---

### Phase 11: Patient transfer between hospitals · M

**Goal:** a hospital can refer and transfer a mother to another hospital on the platform (D24), without breaking tenancy.

**Includes:**

1. **Transfer request flow:**
   - the sending hospital starts a transfer (reason, receiving hospital, optional receiving location, note);
   - the receiving hospital's admin or care manager accepts or declines;
   - statuses: requested → accepted | declined | cancelled → completed.
2. **On acceptance, one transaction:**
   - the patient, her active pregnancy, readings, risk assessments, alerts, care plans, documents, lab results, data bounds and consents move to the receiving organisation and location;
   - patient-level data bounds carry over;
   - location/organisation-level bounds come from the new hospital;
   - the care team is cleared and must be reassigned by the receiver;
   - the live alert is re-routed to the new care team;
   - band loans and NGO links stay unchanged.
3. **The sender keeps read-only history:**
   - a `TransferredPatientSnapshot` (or a read-only access grant) lets the sending hospital see what it held up to the transfer date, and nothing after;
   - the design doc chooses between a frozen copy and a time-bounded RLS grant, with the RLS consequences of each.
4. **Rules:**
   - one open transfer per patient;
   - the national-ID uniqueness check is run against the receiving hospital before acceptance;
   - every step is in the audit log;
   - she is notified in the app.

**Data:** `PatientTransfer`, plus the history mechanism above.

**API:**
- Web: `Patient Transfers`:
  - Request Patient Transfer
  - List Outgoing Transfers
  - List Incoming Transfers
  - Get Transfer
  - Accept Transfer
  - Decline Transfer
  - Cancel Transfer
- Mobile: `My Profile → Get My Hospital` shows the new hospital.

**Frontend needs:** a transfer button on the patient page; incoming and outgoing lists in governance; a "transferred out" read-only badge.

**Done when:**
- RLS tests prove the sender sees nothing new after the transfer and the receiver sees everything;
- the uniqueness conflict is handled;
- a live alert follows the patient.

**Depends on:** Phases 3, 6, 7.

---

### Phase 12: Analytics, reports and exports · M

**Includes:**

1. **Hospital executive report on the server.** This replaces the frontend pulling every patient page:
   - risk distribution, enrolment trend;
   - alert metrics (time to acknowledge, escalations);
   - staff workload;
   - device coverage (reading days);
   - lab-review turnaround;
   - by date range and location.
2. **WHO ANC indicators per hospital**, only where our data can compute them honestly (for example first contact before 12 weeks; at least one BP measurement in the third trimester). The rest are listed as "not computable".
3. **Exports:** CSV/PDF built in the worker, with a signed download link.
4. **Doctor population insight** (MC-041): a staff-only AI summary of trends across the doctor's patients, cached daily.

**API:** web `Reports` folder.

**Depends on:** Phases 2, 3, 6, 8.

---

### Phase 13: Scale and operations · L

**Includes:**

1. **Monthly partitioning** of readings, risk assessments, alert events and audit logs (Postgres declarative partitioning, RLS kept on partitions), with a migration plan.
2. **Hot-table indexes and RLS policy cost:**
   - add a denormalised `organization_id` to the hottest tables, so policies stop joining 3–4 tables per row;
   - EXPLAIN-based review of the top 20 queries.
3. **Load tests:**
   - Locust scenarios: 10,000 simulated bands, 500 staff dashboards, an OCR burst;
   - targets agreed in the design doc.
4. **Observability:** Sentry, slow-query log, alerting on missed `escalate_alerts` heartbeats.
5. **API versioning** (`/api/v1/` alias, `/api/` kept) and drf-spectacular annotations, so Swagger matches Postman.
6. **Data rights:** patient data export (machine-readable) and an account-closure request flow (records retained as required; login removed).
7. **Backups:** a backup and restore drill, written down in DEPLOY.md. The live system is demo-only today (D26). If real users arrive earlier, this item and item 4 move forward.
8. **Real-time updates (option):** WebSocket/SSE for alerts and the calendar, replacing 30-second polling, if load tests show polling cost matters.

**Depends on:** Phases 2, 5.

---

### Phase 14: Nutrition daily logging (to confirm, proposal P3) · L

**Includes:**
- daily food check-in (text, and voice later);
- FatSecret food search (needs an API key);
- meal photo with a "We think this is…, is this correct?" confirm step (MC-020);
- daily Nutrition Score against requirements for her gestational week and conditions (anemia → iron, hypertension → sodium, diabetes → carbohydrate);
- feeds the weekly care plan.

The sources for daily requirements are checked in the design doc.

**Depends on:** Phases 7, 8.

---

### Phase 15: Real health-band integration · L

**Includes:**
- connect the real band (or an approved smartwatch) through the Flutter app to the Phase 5 endpoint;
- calibrate against a cuff;
- measure the 5-minute window rule on real recordings (the paper states it was never tested on band data);
- firmware/version reporting;
- the approved-model list filled with tested devices.

**Depends on:** Phase 5; the hardware.

---

### Phases 16–23 (approved 3 Dec, D27)

The full design for all eight phases — features, data, tenancy, transfer handling, endpoints, sources and cut
lines — is one master document: `2026-12-03-phases-16-23-design.md`. Its §3 lists the cross-cutting decisions the
owner confirms before Phase 16 starts. Each phase below is about one builder-day at the pace of Phases 8–15 (L on
this file's scale) and names a cut line in the master document.

#### Phase 16: Foundations and the antenatal visit · L

Feature switches on `ModuleRegistry` (absent = on, safety features locked), plumbing for the two new roles
(`ngo_field_worker`, `family_member`), recording of auth events and AI usage, shared sync and PDF helpers, obstetric
history and risk flags (display only), the structured antenatal visit with IOM 2009 weight gain; visit BP/HR go
through the existing reading path. **Depends on:** Phases 0–15.

#### Phase 17: ANC schedule, reminders and the clinician's day · L

WHO 2016 eight-contact schedule with per-contact checklist, clinical reminders (GDM screen, aspirin review, Td, IFA)
as care activities that never prescribe, clinician task inbox and SBAR handover, alert response-time dashboard.
**Depends on:** Phase 16.

#### Phase 18: Birth, postnatal care and mental health · L

The episode runs to postnatal discharge (`end_episode()`, which also stops ended pregnancies' alerts from climbing),
birth record and newborn basics, WHO 2022 postnatal contacts, EPDS/PHQ-9 with the new `mental_health` alert source,
antenatal card and discharge summary PDFs. **Depends on:** Phases 16, 17.

#### Phase 19: Patient-app companions, family access and teleconsult · L

Baby-movement log (no count-to-ten threshold, per WHO ANC 2016 B.2.1), contraction timer (guidance only), birth
preparedness plan, family member access with the new `family_access` consent, video-link appointments through a
provider interface. **Depends on:** Phases 16, 18.

#### Phase 20: Content, announcements and support · L

Content override layer with approval (tips, server-side consent texts, email templates, danger-sign wording; alert
emails and clinical rules locked), weekly content with an Urdu audio slot, announcements and a support desk.
**Depends on:** Phases 16, 18, 19.

#### Phase 21: NGO field work and the referral loop · L

Field-worker accounts with offline home visits (idempotent `client_id` sync, checklists, danger-sign screening, GPS
check-in) on NGO-owned data under her community-outreach consent, community referral closed loop to a hospital
(status back to the NGO, never clinical detail), feedback surveys. **Depends on:** Phase 16.

#### Phase 22: NGO operations · L

Camp screening against the existing safety-net table, supplies inventory, live ambulance positions with a
straight-line ETA (routing provider interface), crew rota and training records, donor/impact report PDF with the
`<5` rule. **Depends on:** Phases 16, 21.

#### Phase 23: Admin: billing, AI cost, security, bulk onboarding, compliance · L

Plans, trials, derived usage and invoices as records (manual mark-paid), AI cost dashboard, security centre with an
admin IP allow-list, bulk CSV onboarding through the existing services with a dry run, compliance exports and
retention settings. **Depends on:** Phase 16 (data), all earlier phases (usage counters).

---

## 6. Open items to raise when their phase starts

- **Phase 0:** the new OpenRouter key (user puts it in `.env` and Railway; never pasted in chat); Railway login.
- **Phase 1:** GeoNames licence and file choice; how existing free-text countries map to codes.
- **Phase 3:**
  - the user sees the source-checked threshold table and the Medium/High derivation before code;
  - how long "sustained normal" must last before a vitals alert closes;
  - how long a carried-forward glucose stays valid.
- **Phase 5:** how the band's raw stress and activity measures map to the model's 0–10 scores.
- **Phase 6:** confirm the storage bucket after the Railway check; the EasyOCR / Python 3.14 spike result.
- **Phase 7:** the Resend plan and quota; the test inbox address.
- **Phase 9:** TOTP for platform admins (yes/no); how platform admins are created.
- **Phase 11:** the sending hospital's history: a frozen copy vs a time-bounded RLS grant. Decided as the builder's call: a frozen copy (see the Phase 11 design doc).
- **Proposals P1–P6** above, if not confirmed sooner.
