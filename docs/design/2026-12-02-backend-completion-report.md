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
