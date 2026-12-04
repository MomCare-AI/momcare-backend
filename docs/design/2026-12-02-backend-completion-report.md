# Backend roadmap: completion report (2 Dec 2026)

All 16 roadmap phases (0–15, with 10 split in A/B) are merged to `main` and deployed to Railway; the live API
(`https://api.momcare.solutions/health/`) answered `status: ok` after every deploy. Each phase has a design doc in
`docs/design/2026-12-01-phase-*-design.md` holding its full list of **Builder's calls**, its **Deferred** list,
named clinical sources and verification results; this file only indexes them and collects what is left for people.

## Pull requests

| Phase | PR | Notes |
|---|---|---|
| 0 Baseline repair | pushed directly to main | CI on Postgres, Sentry dep, DEPLOY truth pass |
| 1 Validation and security | pushed directly to main | |
| 2 Background jobs | #27 | |
| 3 Safety net and steady alerts | #28 | strict onboarding behind `MOMCARE_STRICT_ONBOARDING` (off in production) |
| 4 Mobile auth, sessions, consents | #29 | |
| 5 Device ingestion | #30 | |
| 6 Documents and OCR | #31 | |
| 7 Notifications and alert email | #32 | |
| 8 Clinical workflows | #33 | |
| 9 Super-admin console | #34 | |
| 10A NGO portal part 1 | #35 | |
| 10B NGO emergencies and outreach | #36 | |
| Hotfix: hospital sign-in 500 under the production role | #37 | found by the restricted-role API check |
| Hotfix: Invite Staff 500 under the production role | #38 | same |
| 11 Patient transfer | #39 | |
| 12 Reports and exports | #40 | |
| 13 Scale and operations | #41 | |
| 14 Nutrition daily logging | #42 | |
| 15 Band integration (backend side) | #43 | no hardware: tooling only, nothing validated |

Final suite: **2886 passed, 5 skipped**; ruff, mypy, lint-imports, `makemigrations --check`, OpenAPI 0 warnings,
`verify_rls.py` and the restricted-role newman run (`RESTRICTED=1 scripts/api_check/full_local.sh`, 470 requests ok,
only the three AI-without-key 503s) all green at the last phase.

## The most consequential builder's calls

(Every call, with its reason, is in its phase's design doc.)

- **P1–P6 adopted as recommended** (Phase 0).
- **Strict onboarding off in production** (`MOMCARE_STRICT_ONBOARDING`): DOB and first-visit labs are required
  everywhere except the live portal until the frontend sends them (Phase 3).
- **Safety-net thresholds** from WHO/MEOWS/ADA with the source table in the Phase 3 doc. A vitals alert closes only
  after 30 min **and** 6 Low readings. Glucose is carried for 7 days, and a value < 70 for only 24 h. The flag rate
  was measured on public UCI data only.
- **EasyOCR** in its own worker and queue. Storage is S3-compatible when a bucket is set, otherwise Postgres
  (Phase 6).
- **Platform-admin TOTP** built but not enforced in production (`MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED=False`)
  (Phase 9).
- **Patient transfer uses a frozen snapshot** for the sender, not a time-bounded RLS grant (Phase 11).
- **Hot-table tenant column written by the database**, never by code. Partitioning is plan-only (Phase 13).
- **Food search falls back to a USDA SR28-derived table** without a FatSecret key. Meal-photo recognition never
  guesses (Phase 14).
- **ISO 81060-2 criterion 1 is judged only on at least 255 pairs from 85 women.** No device is marked validated
  (Phase 15).

## Left for people (Railway and the team)

Nothing below is needed for the current live portal to keep working; each item switches on something already built.
Full steps are in `DEPLOY.md`.

1. **Run `scripts/verify_rls.py` against production** (as the owner role) after the latest migrations. It was never
   run on production from here, because there are no production DB credentials in this environment.
2. **Redis, `worker`, `beat`** (DEPLOY "Background jobs"). Until then every job runs inline in the request.
3. **OCR worker** (`ocr-worker`, needs Redis) and optionally a **private bucket** (DEPLOY "Documents and OCR").
4. **Crons** (or beat once it runs). Each needs a Railway cron service with `${{web.…}}` variable references:
   - `check_device_offline`
   - `send_appointment_reminders`
   - `check_medication_adherence`
   - `generate_ngo_tasks`
   - `escalate_unaccepted_emergencies`
   - `check_heartbeats` (every 15 min)
   - optionally `prune_notifications` (daily)
5. **Environment flags when ready:**
   - `DJANGO_MOMCARE_OPS_ALERT_EMAIL`
   - `MOMCARE_ALERT_EMAILS_ENABLED` + `MOMCARE_TEST_INBOX`
   - `DJANGO_MOMCARE_STRICT_ONBOARDING` (once the frontend sends DOB and labs)
   - `MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED` (once the admin has an authenticator)
   - `DJANGO_FATSECRET_CLIENT_ID/SECRET`
   - `SENTRY_DSN` (safe now: the 3.x startup crash is fixed)
6. **Postgres logging** as the owner role: `log_min_duration_statement = '500ms'` and
   `log_parameter_max_length = 0`.
7. **External uptime monitor** on `/health/` checking `"escalation": {"state": "ok"`.
8. **Backup/restore drill** monthly (DEPLOY "Backups and the restore drill").
9. **`manage.py safety_net_flag_rate --csv`** on the model's own training CSVs (not in the repo).
10. **Clinical review.** An obstetrician (and a dietitian for Phase 14) must review every threshold, timing and
    requirement table before real clinical use.
11. **Hardware (Phase 15).** Follow `docs/band-hardware-runbook.md`: connect the band through the app, record, cuff
    checks, replay, then validate.
12. **Frontend and mobile app:** consume the new endpoints. Both Postman collections in `docs/api/` are the contract.

## Expansion complete: Phases 16–23 (3–4 Dec 2026)

The eight phases of the expansion approved on 3 Dec (decision D27; master design
`2026-12-03-phases-16-23-design.md`) are built. Each has its own design doc with every **Builder's call**, its
**Deferred** list, named sources, fault injections and verification results.

| Phase | PR | Design doc | In one line |
|---|---|---|---|
| 16 Foundations and the antenatal visit | #53 (merged, live) | `2026-12-03-phase-16-foundations-design.md` | feature switches per hospital, the two app-only roles, sign-in and AI-usage metering, obstetric history, the structured ANC visit with IOM weight gain |
| 17 ANC schedule and the clinician's day | #54 (merged, live) | `2026-12-03-phase-17-clinician-day-design.md` | WHO 8-contact schedule, clinical reminders that never prescribe, task inbox and SBAR handover, alert response times |
| 18 Birth, postnatal care and mental health | #55 (merged, live) | `2026-12-03-phase-18-birth-postnatal-design.md` | the episode to postnatal discharge (`end_episode()`), birth record and newborns, EPDS/PHQ-9, antenatal card and discharge summary PDFs |
| 19 Patient-app companions, family access, teleconsult | #56 (merged, live) | `2026-12-03-phase-19-patient-app-design.md` | baby-movement log, contraction timer, birth plan, consented read-only family access, video-link appointments |
| 20 Content, announcements and support | #57 (merged, live) | `2026-12-04-phase-20-content-support-design.md` | content overrides with approval, weekly content with an Urdu audio slot, announcements, support desk |
| 21 NGO field work and the referral loop | #58 (merged, live) | `2026-12-04-phase-21-ngo-field-design.md` | field-worker app with offline home visits, community referrals closed back to the NGO, feedback surveys |
| 22 NGO operations | #59 (in review) | `2026-12-04-phase-22-ngo-operations-design.md` | camp screening, supplies ledger, live ambulance GPS with an honest ETA, rota and training, impact report |
| 23 Admin panel | this branch's PR (in review) | `2026-12-04-phase-23-admin-design.md` | plans, usage and invoices as records (never a gate), AI cost dashboard, security centre with an admin IP allow-list, bulk CSV onboarding, compliance exports and retention |

What held across all eight: no new tenant table without fail-closed RLS (`scripts/verify_rls.py` grew with each
phase), an NGO session still reads zero rows of every hospital table, the risk engine was never changed (visits,
history, screenings, NGO values and billing never feed it), billing never limits clinical care, and every clinical
threshold, window and cut-off introduced is still **not reviewed by an obstetrician**.

### Left for people after the expansion (collected from each phase's DEPLOY.md notes)

Nothing below is needed for the live portal to keep working; each item switches on or hardens something built.

1. **Migrate and verify** each phase in order as its PR merges, then run `scripts/verify_rls.py` (as the owner role)
   against production -- it has never been run there from the build environment (no production credentials).
2. **Verify once on Railway** that OpenRouter reports a cost: after a real AI call a row in `ai_aiusageevent` carries
   a non-null `cost` (Phase 16); otherwise the AI dashboard shows cost as not reported (it is never estimated).
3. **Crons (or Redis + beat)** for the periodic jobs added in this expansion, each a Railway cron service with
   `${{web.…}}` variable references: `prune_auth_events` (daily, Phase 16), `generate_ngo_tasks` (every 15 minutes:
   NGO low-stock and expiring-certificate tasks, Phase 22; still not scheduled since Phase 10A),
   `prune_ambulance_positions` (daily, once ambulance tracking is in real use, Phase 22). The existing `ai-sweeps`
   cron now also writes the AI summaries and care plans of patients brought in by bulk import (Phase 23).
4. **Her app's switches** (`DJANGO_MOMCARE_APP_FEATURES_ENABLED`), each only once the app's screen ships:
   `fetal_movements`, `contraction_timer`, `birth_plan` (Phase 19); `family_access` with the app's family mode;
   `weekly_content` (Phase 20); `community_link`, `surveys` (Phase 21); `mental_health_self_screening` **only after
   the EPDS licence for commercial digital use is confirmed** with the Royal College of Psychiatrists (Phase 18);
   `teleconsult` **only after** `DJANGO_MOMCARE_VIDEO_JITSI_BASE_URL` points at a self-hosted or contracted video
   service (the default public meet.jit.si is for demos; Phase 19).
5. **`DJANGO_MOMCARE_MOBILE_APP_LINK_BASE`** must be the app's link base: family invitations (Phase 19) and field-worker
   invitations (Phase 21) open the app through it.
6. **`DJANGO_MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED=true`** as soon as a second platform admin exists (Phase 20);
   **crisis helplines**: enter and publish a country's numbers only once confirmed (nothing is seeded); upload and
   approve the Urdu recordings for weekly content (none exists yet).
7. **Optional routing:** `DJANGO_MOMCARE_ROUTING_OSRM_URL` to a self-hosted OSRM for road ETAs (Phase 22; never the
   public demo server). Hospital admins set each branch's coordinates so an ETA to the hospital exists.
8. **The live portal's behaviour changes to handle** (frontend): ending a pregnancy with a live alert answers 409
   `live_alerts` (Phase 18; move to `POST /api/pregnancies/{id}/discharge/`); appointments gain `mode` and
   `join_window` (Phase 19).
9. **Admin panel (Phase 23):** create plans and set subscriptions before issuing any invoice (none exists; payment is
   marked by hand, no gateway, not a tax invoice); before adding the first admin IP rule, check that
   `status.your_address` matches your public IP, and keep the break-glass variable
   `DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED` in mind; hospital and NGO administrators may now turn on
   two-factor sign-in.
10. **Licences and reviews still open** (master design §9): EPDS commercial digital use, verbatim WHO text in a
    commercial product (CC BY-NC-SA 3.0 IGO, incl. the existing PCPNC quotes), the INDB dish table's licence
    (Phase 14), and the **obstetrician's review** of every threshold, schedule window and cut-off from Phases 3–23
    (and the dietitian's for Phase 14) before real clinical use.
11. **Frontend and mobile app:** consume the new endpoints; both Postman collections in `docs/api/` are the contract
    (the API check runs every request green on a fresh database as the restricted role).
