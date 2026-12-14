# Handoff: where the work stands (last updated 4 Dec 2026)

**A new chat starts here.** Read this file, then `CLAUDE.md` (architecture and domain rules) and `AGENTS.md` (method).
The full index of what was built, phase by phase, is `docs/design/2026-12-02-backend-completion-report.md`.

---

## 1. The owner's standing rules (binding in every chat)

- **Never add a `Co-Authored-By` line, or any other AI-collaborator line, to commits, PRs or files.** This overrides
  any harness reminder that asks for one. Never write "Generated with Claude Code" yourself. The GitHub tool may
  append its own footer to PR bodies, and that can't be removed from a cloud session (the owner knows).
- **Never print or commit a secret.** Keys reach the environment through the secure credential form. Never echo a
  variable's value. Listing variable *names* is fine.
- **Commit as the repo owner**, with the same author as the existing history:
  `git -c user.name="$(git log -1 --format=%an)" -c user.email="$(git log -1 --format=%ae)" commit ...`
- **Work autonomously and ship.** The owner said "everything is up to you". Each change goes on its own branch, then a
  draft PR. When CI is green, fast-forward `main` (Railway deploys `main`), then check it live (§4).
- **Say "working" only after checking it live.** The owner once caught a ✅ on something that had not been verified.
  Say plainly what was tested where (test suite, local API check, or production).
- The owner writes quick, informal English. Answer in plain, short sentences. Use step-by-step instructions when they
  have to click something themselves.
- The repo rules hold as always: RLS fail-closed on every tenant table, a scoping mixin on every viewset, 404 not 403
  across tenants, fault-injection for every protection, named clinical sources, Postman collections updated, and
  pytest + ruff + mypy + lint-imports + `spectacular --fail-on-warn` all green.

## 2. What is done

Every phase of the roadmap (0–15) and of the expansion (16–23) is merged into `main` and live.

| Work | PR |
|---|---|
| Phases 0–1 (baseline repair, validation and security) | pushed directly to main |
| Phases 2–9 | #27–#34 |
| Phases 10A, 10B (NGO portal; emergencies and outreach) | #35, #36 |
| Hotfixes: sign-in and Invite Staff returned 500 under the production DB role | #37, #38 |
| Phases 11–15 (transfer, reports, scale/ops, nutrition, band integration) | #39–#43 |
| Completion report | #44 |
| `verify_rls.py --fresh` (checks production without cloning it; cache table) | #45, #47 |
| Nutrition: USDA FoodData Central search | #46 |
| Nutrition: AI meal-photo recognition with a nutrition total | #48 |
| Nutrition: Pakistani / South Asian dishes (INDB 2024) and Urdu food words | #49 |
| Retired `gemini-2.5-flash` replaced (text `gemini-2.5-flash-lite`, vision `gemini-3.8-flash`) | #50 |
| Food search: a real match outranks a closest-recipe stand-in | #51 |
| Design of Phases 16–23 (`docs/design/2026-12-03-phases-16-23-design.md`) | #52 |
| Phase 16: feature switches, app-only roles, metering, obstetric history, ANC visit | #53 |
| Phase 17: WHO 8-contact schedule, reminders, task inbox and SBAR handover, alert response times | #54 |
| Phase 18: birth, postnatal care, `end_episode()`, EPDS/PHQ-9, printouts | #55 |
| Phase 19: movement log, contraction timer, birth plan, family access, teleconsult | #56 |
| Phase 20: content overrides, weekly content, announcements, support desk | #57 |
| Phase 21: NGO field app, community register and consent, referrals, surveys | #58 |
| Phase 22: camp screening, supplies, ambulance GPS + ETA, rota/training, impact report | #59 |
| Phase 23: plans/billing, AI cost, security centre + admin IP allow-list, bulk import, compliance/retention | #60 |
| Docs: report after 22–23; DEPLOY note on worker auto-deploy | #61 |
| Fix: accounts without a hospital work under the production database role | `65dc61d` (no PR) |
| Fix: token refresh has its own rate limit; sign-in records `last_login`; a shift clash names its zone | `6908907` (no PR) |
| Fix: "Hemoglobin A1c" is HbA1c, not haemoglobin; look-alike letters in a test name are read but flagged | `647a9ad` (no PR) |
| Lab reports: vital signs read and stored on Verify, latest of Admission/Discharge columns, an older report raises no alert (`docs/design/2026-12-09-lab-report-vitals-extraction-plan.md`) | 9 Dec, no PR |
| Lab report checks: an unclear photo refused at upload; after OCR an unreadable report, one with no results or another person's name sent back (`docs/design/2026-12-10-lab-report-checks.md`) | 10 Dec, no PR (`15e1caf`) |
| OCR parser: glucose timing printed after the name, a reference range whose dash was lost, cell-count units misread ("X1OA9/L") or printed without the x | 10 Dec, no PR (`7e8b911`, `dbb8bc6`) |
| A verified lab report always refreshes the AI summary (the debounce stays for band windows) | 10 Dec, no PR (`01856ea`) |
| Her latest reading breaks a same-moment tie by the one saved last (`core/common/ordering.NEWEST_FIRST`) | 10 Dec, no PR (`9decb2f`) |
| A new hospital gets its country's time zone (one-zone countries); a branch with no zone takes its hospital's | 10 Dec, no PR (`3ff7d38`, `b941a3e`) |
| Mobile app asks (`docs/api/mobile-app-backend-answers-2026-12-11.md`): CORS allows `X-Client-Type`/`X-App-Version`/`Content-Encoding`; unverified login 403 carries `code: email_unverified`; signup says `email_status`; app config shows a published consent version; she deletes one notice (`DELETE /api/my-notifications/{id}/`); her slots carry `staff_id` and filter by `?staff=`; local `ALLOWED_HOSTS` adds the emulator's `10.0.2.2` | 11 Dec, no PR |
| Her water log (`docs/design/2026-12-11-water-log-design.md`): `/api/my-nutrition/water/`, a day's total beside the cited IOM 2005 drinks reference (never scored); staff food log shows daily water | 11 Dec, no PR |
| Review of her app's `/api/my-*` endpoints (22 confirmed defects fixed): re-registering after a sign-in attempt was a 500 for 90 days (AuthEvent trigger); an enrolled woman's join request is 409 `already_enrolled`; a pre-enrolment closure request passes to the hospital that enrols her; `client_id` replay on symptom reports and food entries; meal-photo confirm row lock; tips and ANC gestational age stop at the birth; `my-visits?kind=pnc` past the antenatal switch; her local day for screening date, care-plan month and the 24-week movement rule and 37-week contraction advice; deactivated doctors' / closed branches' slots not bookable; reschedule needs her open pregnancy; 400 not 500 on impossible dates and NaN coordinates; NGO link code spent on a 409. List in `docs/api/mobile-app-backend-answers-2026-12-11.md` | 11 Dec, no PR |
| Review of the family and sign-in endpoints: a JSON array body or non-text password is a 400 (was 500); an invitation's unused passwordless family account no longer blocks patient sign-up (sign-up takes it over: grants are PROTECT); cancelling an unaccepted invitation signs nobody out; invitation/resend mail throttled `auth_sensitive`; impossible dates in the NGO camp list and console activity filters | 11 Dec, no PR |
| Review of the NGO field app: a malformed item (impossible date, lone surrogate, 400-digit number, deep JSON) no longer 500s the whole batch; de-identification also clears her name from task titles, the cancelled referral's note and checklist text answers (community 0004 widens the visit guard); an offline grant older than her withdrawal is history only; member/consent replays answer `duplicate` before validation; check-in GPS rounded to 6 decimals; distributions only against the worker's own women's visits; `server_time` reaches back 2 minutes (`SYNC_OVERLAP`) so rows still committing are not skipped | 11 Dec, no PR |
| Review of the clinical, emergency, NGO-portal and admin endpoints: every JSON body must be an object and may not hold a NUL or lone surrogate, and a NUL in a query parameter is a 400 (`core/common/parsers.py`, `RefuseNulQueryMiddleware`); re-scoring (`POST .../risk/`) a reading a clinician already resolved raises no new alert (`alerts.services._entered_after`); acknowledge/resolve lock the alert (one acknowledgement; a copy whose level changed is not closed); `is_active` is read-only on the patient PATCH (deactivate endpoint only); `secondary_provider` limited to her hospital; a reading or first-visit labs dated before the pregnancy are 400; lab Verify refuses a non-text unit or a reference value past the column; a birth before a recorded antenatal visit is 400 `after_antenatal_visit`; an ended episode is relabelled only by reopening it (409 `episode_ended`); handover prefill shows only tasks the caller may see and the gestational age frozen at the birth; a new SOS after the handover opens a new case; a corrected destination moves the case to that hospital; a decline/escalation racing an accept never reports it unaccepted; camp PATCH keeps its services and checks 14 days on one end; report/rota dates bounded 1900-2100; NGO accounts take the NGO's country zone; a branch care manager sees only her branches' outgoing transfers; the support screen compares stored phone/national ID by digits and reads a spaced CNIC; the import header is bounded; an invoice total past the column is 400 `too_large` | 12 Dec, no PR |
| Review of staff accounts, band data, appointments, media, care plans and the console: deactivating a staff member ends their sessions and sign-in refuses a deactivated `Staff` record (`users/api/auth.staff_deactivated`; `User.is_active` stays the platform's own suspension); a branch manager can no longer change a hospital admin; an activated staff account keeps its sign-in address (an admin changing it then resetting the password was signing in as them); only an invitation never accepted (no password, never signed in) may be hard-deleted; a band's second silence opens a new "no data" notice (the offline check's `exclude()` matched two different events), and taking a band back ends its open notices so the next wearer gets her own; an impossible window start or a 400-digit number in a band upload is a 400; coverage `?months=` must be ASCII digits; appointment/slot calendar dates bounded 1900-2100, a slot PATCH keeps the 12 h limit, and the sender's calendar no longer drops a transferred woman's past bookings (prefetch, not a join); staff document uploads take only the four patient kinds (allow-list); calibration rematch on a band no longer visible is 409 `band_unavailable`; removing a medicine stops its dose schedule; only its author edits an active care-plan note or medicine (403 `not_author`); AI summary template create/activate/deactivate are audited, and the audit trail's address is DRF's `get_ident` (never the client's X-Forwarded-For) | 12 Dec (night), no PR |
| Review of nutrition, privacy, reports, companion, transfers, visits, delivery, tasks, reminders and MFA: `shared.parse_day` refuses dates outside 1900-2100 (0001-01-01 overflowed the nutrition day loops, 500); a meal photo's re-analyse is row-locked like confirm/discard; her data export locks her user row before the one-live-export check (a double tap built two); an MFA code of non-ASCII digits (`²²²²²²`) is refused (compare_digest raised TypeError, 500); MFA disable refuses a non-text password (Argon2 `.encode()` 500); the MFA login token is spent with `cache.add` (two parallel verifies made two sessions); a birth record re-reads the episode under a lock (a discharge committing meanwhile left a birth on an ended episode); the reminder-to-task route keeps the task inbox's branch reach; visit authors are prefetched from the reader's hospital only | 12 Dec (night), no PR |
| Review of onboarding, join requests, request bodies, band loans, alerts, AI care plans, surveys and routing: form and multipart bodies refuse a NUL like JSON ones (`common/parsers.SafeFormParser`/`SafeMultiPartParser`, in settings and every view's own `parser_classes`; a form login with `%00` was a 500), and `SafeJSONField` does the same for a JSON value inside a form (the NGO application's deeply nested `service_areas` raised RecursionError); sign-up with a non-text email and a phone, an admin-area `parent` and an `X-App-Version` of superscript digits, an EDD of 0001-01-01 or more than 44 weeks away, and a monitoring `year` outside 1900-2100 are 400s, not 500s; a join request is row-locked by enrolment, decline and her withdrawal (the last save won), and a decline note must be text (null was a misleading 409); an email code's attempt count and the last-emergency-contact check are taken under a lock; an NGO band lent to a hospital for a patient with no app account hides her name once her consent is withdrawn (the band payload kept it); two alerts raised at once for one pregnancy queue on the pregnancy row (`alerts.services._queue_raisers`: the second danger-sign report was a 409 and lost); any error reading a care-plan section falls back to the safe plan (a TypeError escaped, 500); survey edit/open/close and the NGO task PATCH are row-locked; an OSRM answer that is not a finite route falls back to the straight line. Left for the owner: a clinician may still close an alert as `recovered` or `pregnancy_ended` (the live portal has buttons for both), registration and NGO applications tell whether an address is taken, `organization/me` PATCH can change the licence number or blank the country after approval, monitoring sessions/notes/statuses are physically deleted, and the allergies PATCH still runs the AI replan inside the request | 12 Dec (night), no PR |
| Review of labs, billing, support, content and the console dashboards: lab Verify refuses a value of 1e9 or more (a 30-digit value raised InvalidOperation in quantize, 500); a lab review PATCH re-reads the status under a lock (racing Verify it wrote its draft fields over the verified ones); console dashboards refuse a date outside 1900-2100 (`to=0001-01-10` overflowed, 500); a voided draft invoice (never issued, no number) is no longer listed to the hospital and has no PDF (it said "Invoice None"); a second redaction of one support message is a 409 (it hit the message trigger, 500); an announcement edit is row-locked and saves only its own fields (racing publish it wrote `draft` back); a content recording refused after it was stored is deleted at once (it never expires, so it stayed forever); the admin IP allow-list cache is cleared again after commit; the billing plan's `included`/`unit_prices` use `SafeJSONField` | 12 Dec (night), no PR |
| Review of the hospital/NGO admin areas, governance, closures, community referrals and outreach: the console activity log reads a bare `since`/`until` date as a date (Django 6's `parse_datetime` took `2026-12-11` as its midnight, so `until=<a day>` left that whole day out) and ignores one outside 1900-2100; `organization/me` PATCH (and the confidence threshold) re-reads the hospital under a lock before its full save (over a concurrent suspension or approved deactivation it wrote `approved`/active back), and so do a location PATCH (it un-deactivated a branch), a camp PATCH (over complete/cancel), a programme PATCH (over close) and a beneficiary PATCH (which also saves only its own fields: it un-exited her); completing or rejecting an account closure re-checks under the lock that it is still the caller's (the console closed the account of a woman a hospital had just enrolled); a hospital's `did_not_attend` opens no NGO follow-up task once she withdrew `community_outreach`; the hospital/NGO status and feature-switch caches are cleared again after commit; a monitoring contact's `recorded_at` is after 1900 (year 1 overflowed the analytics). Left for the owner: an NGO admin can reactivate a member the platform admin suspended (no separate platform marker), and two NGO admins can deactivate each other at once; the hospital audit trail follows a transferred patient's account | 12 Dec (night), no PR |
| Review of sign-in, sessions and documents: every stored caller address (the PHI audit row, a document's mint/download audit, a closure request) goes through `common/net.client_ip` -- `X-Forwarded-For: junk` lost the audit row of a PHI read and answered 500 on a document download, and any first entry was recorded as the address; login and the MFA code are off the 100-a-day anonymous allowance (`LOGIN_THROTTLES`: a hospital behind one address was locked out until the next day); parallel wrong passwords for one address now all count (advisory lock per address); refresh refuses a deactivated Staff row (one deactivated in the Django admin kept refreshing for ever); verify-email and its resend ignore a suspended account (it got tokens); a PDF page renders no larger than an accepted photo (a 200-inch page rendered gigabytes in the web worker); a reset/invite link used twice at once sets one password; `cleanup_media` re-checks an expiring upload under a lock | 12 Dec (night), no PR |
| Review of transfers, family access, bulk import, field sync and supplies: an expected month must be `YYYY-MM` in ASCII digits (a 12-digit year overflowed `date()` and the whole field-sync batch answered 500, sticking the worker's offline queue); a supply item PATCH re-reads it under a lock and saves only its own fields (over a retirement it wrote `is_active` back), and a retirement is locked; every writer for a community member (visit, screening, referral, camp screening, distribution) checks her `community_outreach` consent under a lock on her row (`community.services.outreach_consent_held`), which a withdrawal takes first, so nothing committed behind the de-identification keeps her details; a link code is issued under that lock and a de-identified record is never linked; her family-invitation cap counts under a lock on her account; a shift is 1900-2100 (9999 overflowed the clash message, 500). Left for the owner: bulk-import staff invitations are emailed inside the request, so a later failure leaves emails for accounts rolled back; a receiving care manager may place a transferred woman in any branch of the hospital (not a stated rule either way); a field-sync batch re-sent while its first copy is still running answers 409 for the whole batch | 12 Dec (night), no PR |
| Review of reports, nutrition, companions, birth/postnatal care, visits and tasks: `validators.validate_recorded_at` refuses a year before 1900 (year 1 east of UTC is stored as a BC timestamp the driver cannot read back: a visit or birth record with no LMP/EDD answered 500 on the re-read) and `validate_plausible_moment` (1900-2100) bounds handover shifts and task due times; an antenatal visit and a screening re-read the episode under the alert raisers' key-share lock inside their save (a visit landed after a birth or on an ended episode saved meanwhile; a self-harm screening was stored with no alert while she was told her team would call); a meal entry edit re-reads it under a lock (it brought back an entry she had just deleted); her birth-plan save re-reads the plan under a lock (it wrote a clinician's review away); a FatSecret food id must be ASCII digits. Left for the owner: two population-insight retries of a stale pending row both call the AI; a redelivered export job running beside the original builds two files | 12 Dec (night), no PR |
| Review of notifications, AI, analytics, symptoms, guidance, home and data bounds: the AI summary's snapshot reads the latest note's author through `related_or_none` (after a transfer the sender's author is invisible under RLS: every inline summary in the receiving hospital failed, and her closing summary at deactivation was never written -- code trace, not exercised under RLS); `openrouter_client.generate` returns only text (a list of parts 500'd the template console); the console's AI word limit is 20-1000 (0 cut every summary to nothing); a patient's monthly monitoring total is recomputed under a lock on her row (two sessions saved at once lost one's time). **Left for the owner (important):** with no broker (production today) the AI summary and the care plan run inline from the RiskAssessment post_save hook, i.e. inside the reading's transaction and BEFORE `sync_alert_for` raises its alert: the summary says "no open alert" for the reading that raised one, and a slow provider (3 attempts x 10 s plus shortening passes) can pass gunicorn's 60 s timeout, rolling back the reading, its assessment and its High alert. Running them after commit needs care: the tenant context is a SET LOCAL that ends at commit, so the post-commit work must load by id under the bypass like the worker tasks (untestable on the BYPASSRLS test role) | 12 Dec (night), no PR |
| Review of patients, pregnancies, consents, contacts and registration: the patient PATCH and the pregnancy PATCH re-read their row under a lock before their full save (over a deactivation a nurse's edit reactivated her; over a discharge it put the episode back to active, or cleared a 48-hour watch); a corrected LMP moves an EDD that was derived from the old LMP (a scan EDD stays); `food_allergies` on a patient edit is the onboarding form's short list of words (the model's JSONField took ints, and her care plan then failed on every reading); onboarding's blood group is one of the choices; a blank legacy phone or relation never empties her primary emergency contact; the care-team picker skips accounts the platform suspended, and the branch-manager picker skips inactive accounts and deactivated staff. Left for the owner: a pregnancy can be created already ended (status/outcome_date writable on create -- maybe meant for past pregnancies), and `outcome_date` on an active pregnancy is unchecked; a PATCH can clear the DOB that strict onboarding requires; `edd_source` defaults to "lmp" for an explicit EDD; emergency-contact edit vs removal and the contact-count check are unlocked | 12 Dec (night), no PR |
| Cross-cutting tenancy audit of all 558 routes (scope before lookup, every id in a body, permission classes, 404 not 403, every bypass re-filtered): no cross-tenant PHI path found that production RLS would not refuse. Fixed: `GET /api/organization/me/` and `/organization/me/license-image/` are hospital-staff only (an enrolled patient carries `User.organization` and read the licence number, counts and settings, and minted a link to the licence scan; now the same 404 as no hospital); a band's `recent_events` and `coverage` are filtered to the caller's hospital in the application (an NGO band lent on after another hospital's patient wore it showed that hospital's history, her name as the pairing's actor, wherever RLS is bypassed). Noted, by design: hospital emergency cases are scoped to the hospital, not the branch, like patients | 12 Dec (night), no PR |
| Review of emergencies, ambulance tracking, rota, alert escalation and band ingestion: `resolve_alert` locks the pregnancy before the alert (the order every raiser takes; alert-then-pregnancy deadlocked against a reading or danger sign scored for her at the same moment, one request 500); SOS, hospital emergency requests and the field worker's home location take a phone's raw GPS fix (`core/common/serializer_fields.CoordinateField`, rounded to 6 places; a 7th decimal was a 400); a band window overlapping one already stored is refused (a window shifted by seconds was a new idempotency key, so each shift became another scored reading of the same minutes); a clinician can no longer resolve an alert as `pregnancy_ended`; an ambulance's deactivation locks its row like a dispatch does; an ambulance fix colliding with an earlier case's fix the NGO can no longer see is a rejected item, not a 500 for the whole batch. Left for the owner: acknowledge/resolve carry no level the clinician saw (a Medium alert sharpened to High meanwhile is acknowledged/closed at High -- needs the client to send `seen_level`/`updated_at`, 409 on mismatch); a worsened alert keeps its tier and ladder clock, so a Medium raised 15+ min ago that turns High can jump straight to the admin tier, skipping the clinical team (restart `ladder_started_at` on worsen, or notify every passed tier -- escalation policy) | 12 Dec (night), no PR |
| Review of mental-health screening, clinical monitoring and the NGO admin areas: `care_activity=mental_health_follow_up` is clinicians only (`patients/api/views.CLINICIAN_ONLY_CARE_ACTIVITIES`: a hospital_admin got the named list of women with a positive screen, 403 `clinicians_only` now, and the exact KPI count, `null` now -- the executive report's "<5" counts stay theirs); `GET /api/meta/screening-instruments/{code}/` gives anyone but hospital staff the questions without option scores, `max_score`, `threshold` or `threshold_note` (her app drew the questionnaire with every score and the cut-off, design C4: she never sees a score, threshold or label); the sender's frozen copy at a transfer leaves out mental-health alerts like the screenings (a High one says she answered the self-harm question). Monitoring and NGO areas: nothing new | 12 Dec (night), no PR |
| Sweep of every query parameter (205 reads; ordering, paging, UUID filters, large integers all checked): the NGO register's `?admin2=` needs ASCII digits ("²" passed `isdigit()` and `int()` raised, 500); the NGO home-visit list's `?from`/`?to` refuse an impossible date (Django 6's `parse_date` raises on 2026-02-30, 500), a year outside 1900-2100 and from after to; a supply ledger's period refuses a date it cannot read (it dropped the filter and returned the whole ledger) and from after to. Left for the owner: an unknown `?workflow=`/`?care_activity=` on the patient list returns the whole roster (the alert list ignores unknown values on purpose so old clients are never refused) | 12 Dec (night), no PR |
| Over-posting sweep of every input serializer (writable fields traced to their save): a staff member's own record is their profile unless they are the hospital admin (a nurse managing a branch she is assigned to "managed" herself and could give herself the provider role or change her branches); a branch manager's `locations` edit keeps the branches another manager is responsible for (the list replaced the whole set, removing a nurse from a branch they do not manage); `DeviceSerializer.status` is read-only (a band registered as "assigned" with no wearer could never be paired, with no DeviceEvent). Left for the owner: a hospital's `name` and `license_number` stay editable by its admin after approval with no re-review or record (the NGO profile PATCH takes contact fields only) -- lock them once approved, or send a change back for review; a hospital admin can still change (demote) their own role, even as the hospital's only admin, leaving nobody who manages staff | 12 Dec (night), no PR |
| Review of the NGO band programme: discharge frees an NGO band lent to HER from the ended pregnancy (loan kept; left on it she could never pair it again); `mark_returned` resolves the last wearer's open band notices under the bypass (left open, `check_device_offline` skipped the band and the next wearer never got a no-data notice); a borrowing hospital cannot PATCH an NGO band (its model decides `unverified_device`; 403 `ngo_band`); staff assigning a band lock the device row (two assigning one band at once silently took it from the first woman); automatic allocation uses `skip_locked` (a second allocation at once said `no_stock`); NGO band serials are taken case-insensitively like pairing; a retired band cannot be lent. Left for the owner: duplicate band applications on a double tap (no lock or constraint; a hospital can reapply while an approved one waits for a band); two concurrent `generate_ngo_tasks` runs roll the loser's whole sweep back (it returns next run); a band from a hospital-made application for a woman without the app returns to the sender's shelf on transfer | 12 Dec (night), no PR |
| Review of the Django admin (every registered ModelAdmin, inlines and FK cascades): a patient's `location`/`organization`/`user` are read-only on change (a branch moved to another hospital fired the database cascade for readings/assessments/alerts only: a record split across two hospitals with no transfer) and so is the deprecated emergency-contact mirror; a pregnancy cannot be added, nor its patient/status/outcome/watch/discharge fields edited (episodes end only through `end_episode`), and the inline shows status read-only with no add; a location's organization (on change) and its deactivation fields are read-only (the actions keep the 0-active-patients rule); a band's assignment/status/ownership fields are read-only and bands are never deleted; users, staff, roles and device models are never deleted (a user delete nulled alert acknowledgements and 500'd on the append-only AuthEvent trigger); an account in use keeps its email, organization and NGO; a role's code is read-only; a deactivation request is decided only by its actions; risk assessments are not re-saved; an NGO info request is never added from the admin (an empty form inserted a NULL ngo, 500). Tested in `core/common/tests/test_admin_safety.py`. Left for the owner: the admin's hospital deactivate/reactivate actions and `is_active` write no PlatformAuditLog; tips are edited outside the Phase 20 approval flow; notifications (unread too) can be deleted in the admin; staff/user `is_active` toggled in the admin skips `end_all` (user `is_active` is still editable) | 12 Dec (night), no PR |
| Review of background jobs and sweeps: a summary job still waiting on the AI service when staff deactivated her no longer replaces the frozen deactivation summary (`is_active` re-read on the locked row); `escalate_due_alerts`, `check_device_offline` and `escalate_unaccepted` run each row in its own savepoint and log a failure (one alert's notification error rolled back every climb of the run and failed again every minute: escalation stopped for every hospital); a report export is built and its link minted only while the requester still holds the role and branches it needed (`exports.requester_may_read`: a demoted admin kept downloading the whole patient list); a printout queued before a transfer is not built after it (it printed the receiver's MRN in the sender's PDF). Two tests computed "one hour ahead" at collection and failed on a 3 h 48 min suite run: they read the clock when they run now. Left for the owner: AI usage rows are written on commit, so a call whose savepoint rolls back after the paid call is not counted; the care-plan retry sweep counts hospitals with AI care plans off against its per-run cap; the care-plan and meal-photo workers hold a transaction across their AI calls; concurrent `check_device_offline` runs can open two notices; SMTP refusals log the address | 12 Dec (night), no PR |
| Review of appointments and teleconsult: the no-show care activity drops a woman who attended an appointment booked before the missed one (it matched `created_at` only, so she stayed listed for 30 days); `appointment_no_show` is a switchable care activity keyed on `appointments` (off: 403 on the list, null count; nobody could rebook her); a slot PATCH locks the old and new clinician's Staff rows (id order) before the slot, like `create_slot` (two PATCHes, or a PATCH and a POST, both passed the overlap check); booking and the reminder sweep lock only their own row (`of=("self",)`: FOR UPDATE on the joined branch/clinician/patient rows made bookings at a branch queue and skipped reminders); the video-link audit stores `client_ip` (the proxy's address before); a refused completion in the appointment PATCH keeps none of its notes; a slot is at most two years ahead (a year-9999 slot made booking and her list 500). Left for the owner: deactivating a clinician or closing a branch leaves her future appointments booked (reminders still sent, nobody at the hospital told) -- refuse until they are moved, or cancel them and tell her?; no limit on how many upcoming bookings one woman holds; a video reminder still says "open the app to join" after teleconsult is switched off | 12 Dec (night), no PR |
| Review of family access (Phase 19 P4, the family email, acknowledge-presence): invitations and re-sends are capped at 20 a day per woman (`FamilyInvitationDailyThrottle`, beside `auth_sensitive`): the cap on live grants did not bound the mail, since revoking frees the slot, so an invite/revoke loop sent about 14,000 invitation emails a day to any addresses. The five views, mental-health exclusion, consent/grant re-checks, token rules and presence link were checked and are sound. Left for the owner: **an invitation creates a passwordless `family_member` account for any address, never removed, and staff onboarding, NGO application and approval refuse an existing email -- a patient can block a doctor's or NGO's address (create the account only at acceptance, or let those flows take over an unclaimed family account)**; the 409 `address_not_available` tells a patient which addresses are staff/NGO accounts; a stranger's unfinished patient sign-up on the invitee's address leaves the invitation asking them to sign in; grants survive discharge and the alerts view spans every pregnancy; the presence link works after the alert is resolved or `family_alerts` withdrawn; the family list ignores her hospital's `family_access` switch | 13 Dec (night), no PR |
| Django admin sign-in under the production role: a platform administrator belongs to no hospital and no NGO, so the users table's policy hid the account from the admin login form (every correct password refused) and from the session lookup (a signed-in owner came back anonymous). `AdminRLSBypassMiddleware` now resolves the session's account under the bypass and runs the login form under it; the rest of the admin is bypassed only for a signed-in **active staff** account (was any signed-in account). Proven under a NOBYPASSRLS role (`core/common/tests/test_admin_login_under_rls.py`, fault-injected on both halves). Also: `test_admin_safety` no longer imports `modules` (the import-linter contract was broken since batch 18), and a batch 21 test's mypy nit. Owner's note: the live superuser's password was reset on 13 Dec with `changepassword` inside `railway ssh --service web` (prefix `DATABASE_URL=$MIGRATION_DATABASE_URL`, the app role cannot see the account; Python is `.venv/bin/python`) | 13 Dec, no PR |
| Email contents out of the logs: the worker's "Task received" line (and its failure/success lines and task events) printed `email.send`'s arguments -- the whole message: sign-up codes, password-reset and invitation links valid for days, the address -- into the Railway logs, through the JSON formatter's copy of Celery's log data. `email.send` now has `base=RedactedArgsTask` (`core/common/tasks.py`): `apply_async` sets `argsrepr`/`kwargsrepr` to "(redacted)", which covers `enqueue`, direct calls and Celery's retries; the worker still gets the real arguments. The HTTPS backend logs a recipient as `d***@example.com` (`email_backends.masked`). Every other task passes ids only. Tested in `core/common/tests/test_email_logs_redacted.py` (fault-injected: 5 of 6 fail without it). Lines already in the Railway logs before this deploy still hold codes and links. Owner's note, same day: every email fails at Resend with 403 "The momcare.solutions domain is not verified" -- re-checked 13 Dec 12:55 UTC by a send to Resend's test inbox `delivered@resend.dev` with the server's own key (send-only, cannot list domains). The domain must be verified in the SAME Resend team the `DJANGO_RESEND_API_KEY` key was made in, or a new send-only key made there and set on the services that send email | 13 Dec, no PR |
| Review batch 22 (band calibration, medicines, meta endpoints, console settings): **calibration** -- the 255-pair / 85-woman gate counted cuff rows, so three cuff readings during one band window (one band value) were three pairs and 85 band values could pass it (now one pair per window, the cuff reading closest to the band's own measurement kept; `same_window` counted); a window made before the band reported firmware was filed under its current firmware; a re-match beside a void wrote the void back to empty (both re-read under a row lock, re-match saves its fields only); a double-submitted check was stored twice (409 `duplicate_check`); a check before the band was put on her named her as wearer (400 `no_wearer`); `validated_firmware` sent as input was silently ignored (now 400 like `clinically_validated`); revoke now takes the model-row lock grant takes; `replay_band_recording` refuses millisecond epochs, >31-day spans and 400-digit numbers and reads a trailing comma instead of crashing. **Medicines** -- a taken dose cleared the missed-days flag and the next hourly sweep reopened it over the same three days (everyone told again; a new streak must now start after the day it was cleared); a stopped or ended schedule put back kept its old start date, so the stopped days became missed doses and flagged her within the hour (now a fresh start, today); the staff timeline stored placeholder doses for any future range (dose rows now never past her today). **Meta** -- `/api/app/config/` answered 500 to a 4,301-digit `X-App-Version` and ran under the anonymous 100/day limit per address (now the `meta` scope); a province changed or cleared without a district kept the old district. **Console** -- IP allow-list changes are serialised (advisory lock, rule re-read under it: two admins could each switch off the other's rule and shut everyone out, or write back a stale cidr); a platform account's two-factor setup is refused outside the allow-list (403 `ip_not_allowed`, event reason `mfa`); the audio upload refuses a `note` sent as a file before storing anything (was 500 after the file was stored) and removes a draft's replaced recording unless another version or row still names it; unsaved-upload expiry reads `retention.effective`. Left for the owner: a pre-Phase-15 `clinically_validated` model with no firmware list can only be cleared by granting then revoking a placeholder validation (no "revoke legacy flag" action); `load_admin_areas --geonames-admin2` adds a second copy of a seeded district instead of linking it; `/api/meta/validation-rules/` says org names up to 200 characters while a location takes 120 and an NGO application 150; with `ai_care_plans` off a hospital's generic weeks fill the fallback-retry sweep's 50 per run; the `care_plan_missing`/`care_plan_review` filters compare the server's UTC date, not the hospital's; a consent text is served without re-running its kind's checks (by design: dropping one she agreed to is worse) | 14 Dec, no PR |

Since 9 Dec, changes went straight to `main` from a local checkout because `gh` is not signed in there (no PR to open).
Local full suite on 9 Dec before the lab-report push: 3733 passed, 1 skipped.
Local full suite on 10 Dec, `main` at `cbddd3d` (after the report checks, OCR parser and summary fixes): 3795 passed, 1 skipped.

Last verified state (4 Dec 2026, `main` at `6f6d2be`):

- **Test suite:** 3657 passed, 5 skipped.
- **Restricted-role API check:** 740 requests OK.
- **Production:** `/health/` is all OK (database, Redis, worker, escalation, AI).
- **Production RLS:** `verify_rls.py --fresh` passed 171 checks on 126 protected tables.

The only open PR is **#26**, a Dependabot dependency bump. It is untouched, and it is not this work.

## 3. Production (Railway)

- **Site:** frontend at `https://momcare.solutions` (Vercel); API at `https://api.momcare.solutions`.
- **IDs:** project `8ba86659-af75-4ace-9fd9-9f27ae84e926`, environment `7203f0c1-b8eb-4847-a975-32b33554330f`.

| Service | ID | What it is |
|---|---|---|
| web | `4f353162-a4c4-4dde-bc2a-583fb7ebed0b` | the API. **Auto-deploys `main`.** |
| worker | `6001e30b-7c69-4b34-a1e5-638c1d25039a` | Celery, queues `default,ai,email`. **No auto-deploy yet.** |
| beat | `5933b9af-daa2-4c08-a398-49dc4c2d58fd` | the scheduler: every periodic job, including `generate_ngo_tasks`, `prune_auth_events`, `prune_ambulance_positions`. **No auto-deploy yet.** |
| ocr-worker | `a3185fc6-a9df-4a6f-88e7-17f3d2dbc321` | Celery, queue `ocr` (EasyOCR). **No auto-deploy yet.** |
| Redis | `4316ecbc-018b-40d0-b4d9-54b0510fe0be` | broker |
| Postgres | `3f5c43de-09c2-46f2-95e8-a16b8a98ec3b` | the app connects as the restricted `momcare_app` role |
| rls-check | `d5cc6d31-8ba9-4231-9d9b-354c755c959c` | runs `python scripts/verify_rls.py --fresh` as the owner role. Redeploy it at a SHA to check production. |
| food-check | `9b58a14a-1688-4773-a8ed-96318868118f` | one-off job runner, using web's variables (restricted role) |
| ai-sweeps, escalate-alerts | `76de7ce0-…`, `b585277a-…` | old crons, schedule removed (beat does their work). They can be deleted. |

**Auto-deploy for worker, beat and ocr-worker is still missing.** They were created through the API, and a project
token cannot create the GitHub trigger. Until 4 Dec they were stuck on a pre-Phase-16 commit. **The owner was asked to**
open each one → Settings → Source → connect `MomCare-AI/momcare-backend`, branch `main`, automatic deploys on. Until
that is done, deploy all three yourself after every merge (§4).

**Variables on web** (names only; worker, beat and ocr-worker reference web's):

- Django and security: `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, CORS/CSRF, refresh-cookie settings,
  `DJANGO_NUM_PROXIES=1`.
- Database and Redis: `DATABASE_URL` (restricted role), `MIGRATION_DATABASE_URL` (owner role), `REDIS_URL`.
- Email: `DJANGO_EMAIL_*` (Resend).
- Other: `DJANGO_OPENROUTER_API_KEY`, `DJANGO_FATSECRET_CLIENT_ID/SECRET`, `DJANGO_USDA_FDC_API_KEY`,
  `DJANGO_MOMCARE_ALERT_EMAILS_ENABLED=true`, `DJANGO_MOMCARE_OPS_ALERT_EMAIL` (a reference to the support email),
  `DJANGO_MOMCARE_MEAL_VISION_MODEL=google/gemini-3.8-flash`.

`DJANGO_MOMCARE_APP_FEATURES_ENABLED` is
`documents,ngo_band_application,fetal_movements,contraction_timer,birth_plan,weekly_content,community_link,surveys`.
Three are **kept off on purpose**:

- `mental_health_self_screening`: wait until the EPDS licence for commercial digital use is confirmed.
- `family_access`: wait until the app has its family screens.
- `teleconsult`: wait until there is a self-hosted or contracted video service (the default meet.jit.si is for demos
  only).

**Not set:**

| Variable | Effect of leaving it unset |
|---|---|
| `SENTRY_DSN` | Sentry stays off |
| `DJANGO_MOMCARE_TEST_INBOX` | none; it is only for trying alert emails safely |
| `DJANGO_MOMCARE_MOBILE_APP_LINK_BASE` | defaults to `momcare://`; set it to the app's real link base once the app has one |
| `DJANGO_MOMCARE_STRICT_ONBOARDING` | stays off until the frontend sends DOB and first-visit labs |
| `DJANGO_MOMCARE_PLATFORM_ADMIN_MFA_REQUIRED` | stays off: the admin has no authenticator yet |

**External services** (all verified live):

- **FatSecret:** Premier Free plan, IP restriction set to `0.0.0.0/0`, because Railway's outgoing IP changes.
- **USDA FDC:** API key in the `X-Api-Key` header.
- **OpenRouter:** text and vision AI.
- **Food search:** the order is the INDB dish table → FatSecret → USDA → the local SR28 table.
- **Meal photo:** a biryani photo at 400 g gave a total of 416 kcal.
- **OCR worker:** reads documents.

## 4. How to operate Railway from a cloud chat

Railway's GraphQL API is at `https://backboard.railway.com/graphql/v2`. The **production project token** is saved as a
network secret on this cloud environment for host `backboard.railway.com`, in header `Project-Access-Token`; the proxy
injects it. Never print it. If a chat runs in a different environment and gets 401/403, ask for it with the
credential form and never in chat. Helper (save it as `rw.sh` in the scratchpad):

```sh
#!/bin/sh
curl -s -X POST https://backboard.railway.com/graphql/v2 -H "Content-Type: application/json" -H "Project-Access-Token: proxy-injected" -d "$1"
```

**After every merge to `main`**, given the full SHA:

1. Poll web until its latest deployment is `SUCCESS` with `meta.commitHash` = the SHA:
   `{ service(id:"<web>") { deployments(first:1) { edges { node { status meta } } } } }`
2. Deploy worker, beat and ocr-worker at the same SHA (until they auto-deploy):
   `mutation { serviceInstanceDeployV2(serviceId:"<id>", environmentId:"<env>", commitSha:"<SHA>") }`
3. Check `curl -s https://api.momcare.solutions/health/`. `status`, `database`, `redis`, `worker.state` and
   `escalation.state` must all be `ok`.
4. Redeploy **rls-check** at the SHA. Read `deploymentLogs(deploymentId:…, limit:1000) { message }` until a line says
   `All checks passed` or `check(s) failed`.
5. Confirm all four services (web, worker, beat, ocr-worker) show the same commit.

**A one-off job on production** (read-only checks, data questions):

- Set food-check's start command with
  `serviceInstanceUpdate(serviceId, environmentId, input:{startCommand, restartPolicyType:"NEVER"})`.
- Use the form `python manage.py shell -c "import base64; exec(base64.b64decode('<b64 of the script>').decode())"`.
  Raw code with newlines silently ran nothing; base64 works.
- Deploy it at the `main` SHA and read its logs. Print a unique prefix on every line so you can find your output.

**What the project token cannot do:** create GitHub deploy triggers or connect a repo (`deploymentTriggerCreate` →
"Bad Access", `serviceConnect` → "Not Authorized"). The owner does those in the dashboard. Other calls used
successfully: `serviceCreate`, `serviceInstanceUpdate` (start/build command, cron, restart policy),
`variableUpsert`, `variableCollectionUpsert`, `variables(unrendered:true)`, `templateDeployV2`.

## 5. What is left

**For the owner:**

1. Railway → Source → auto-deploy `main` for worker, beat and ocr-worker (§3).
2. Reset the FatSecret client secret, because it was shown in a screenshot. Put the new one in Railway, or hand it
   over through the credential form.
3. Delete the Railway project token when Railway work is finished.
4. Decide on Dependabot PR #26 (it can be tested and merged on request).

**For people other than the owner** (each detailed in the completion report's "Left for people after the expansion"):

- **Clinical review:** an obstetrician reviews every threshold, window and cut-off (Phases 3–23), and a dietitian the
  nutrition parts (Phase 14). This is needed before real clinical use.
- **Licences:** EPDS commercial digital use; the verbatim WHO text we quote (CC BY-NC-SA 3.0 IGO); the INDB dish table.
- **Real band testing:** there is no hardware yet. Follow `docs/band-hardware-runbook.md`.
- **Content:**
  - the Urdu audio for weekly content (none recorded yet);
  - the remaining pregnancy weeks (19 are seeded);
  - confirmed crisis helpline numbers (none seeded, on purpose).
- **Set-up in the product:**
  - Hospital admins set each branch's coordinates (needed for the ambulance ETA).
  - NGO admins link crew members to field-worker accounts.
  - The platform admin creates plans and subscriptions before issuing any invoice.
  - Check `status.your_address` before adding the first admin IP rule. The break-glass variable is
    `DJANGO_MOMCARE_PLATFORM_ADMIN_IP_ALLOWLIST_DISABLED`.
- **Frontend and mobile app:** build the screens for the new endpoints. The contract is the two Postman collections in
  `docs/api/`.
- **Live portal changes to handle:**
  - Ending a pregnancy with a live alert now answers 409 `live_alerts`; use `POST /api/pregnancies/{id}/discharge/`.
  - Appointments gain `mode` and `join_window`.

**Engineering not built (only on request):** `.claude/skills/momcare-*` content; SSE/WebSocket (deferred by decision);
a payment gateway; tax invoicing; Urdu shaping in PDFs (a spike found it unreliable).

## 6. Where to read more

| File | What |
|---|---|
| `docs/design/2026-12-02-backend-completion-report.md` | index of every phase, PR and the "left for people" lists |
| `docs/design/2026-12-01-backend-roadmap-design.md` | roadmap tracker and decisions not to revisit |
| `docs/design/2026-12-03-phases-16-23-design.md` | master design of the expansion |
| `docs/design/2026-12-0{1,3,4}-phase-*-design.md` | each phase's builder's calls, deferred list, sources, fault injections |
| `DEPLOY.md` | every variable, Railway steps, post-deploy checks |
| `scripts/api_check/` | `RESTRICTED=1 scripts/api_check/full_local.sh` runs both Postman collections as the production role |
