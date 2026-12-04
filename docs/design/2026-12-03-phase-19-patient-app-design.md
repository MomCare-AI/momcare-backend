# Phase 19: Patient-app companions, family access and teleconsult

**Date:** 2026-12-03 · **Status:** In review · **Branch:** `feat/phase-19-patient-app` (stacked on
`feat/phase-18-birth-postnatal`)
**Master design:** `2026-12-03-phases-16-23-design.md` §0–§4 (X4 the family role, X5 the `family_access` consent, X6
switches, X7 offline replay, X12 provider interfaces, X13 the new-table checklist), §5 (P1–P4, C10), §6 "Phase 19",
§7, §8, §9. Roadmap tracker row 19. Plan: this document.

## Goal

Give her app the companions the master design lists -- a baby-movement log that is not a kick counter, a
contraction timer that never turns a number into advice, a birth preparedness plan her care team can read -- let her
share five fixed, read-only views of her pregnancy with family members she invites, and add video appointments with
a link that leaves only through two endpoints. All five items were built; the cut line (teleconsult) was not needed.
Weekly content and Urdu audio stay Phase 20.

## What was built

### 1. Baby-movement log (P1)
- New app `modules/pregnancy/companion` (label `companion`): `FetalMovementLog` (`companion.0001–0002`, RLS on
  `organization_id`, copied from her patient): when, how long, an optional count she keeps for herself, the pattern
  compared with usual (`as_usual` / `less_than_usual` / `none`), a note, `client_id`, and the danger-sign report it
  filed.
- **No numeric limit, no judged count.** `less_than_usual` or `none` **always** files `reduced_fetal_movement`
  through `symptoms.services.create_report` in the same transaction: the one existing path raises (or sharpens) the
  High symptom alert; never a `VitalReading`, never a risk change (D19). Her answer carries the sourced "contact your
  maternity unit now, do not wait until tomorrow" (English + Urdu) and her hospital's phone.
- Enrolled, from 24+0 weeks (gestation on the day the session started; unknown dating never blocks her), until the
  birth (409 `too_early` pointing at `my-symptoms`, `postnatal_phase`, `pregnancy_not_active`). A replay of the same
  `client_id` returns the stored log (200, `sync_status: duplicate`) and files nothing again; a concurrent replay that
  loses the race on the unique constraint returns the winner.
- `GET /api/meta/fetal-movement-guidance/` serves the text with its sources and `kick_count_limit: null`.

### 2. Contraction sessions (P2)
- `ContractionSession` (RLS): her saved timer session -- the list of contractions (start, end) and a note. Checked
  on the way in: 1–200 contractions, in order, not overlapping, each 1 s–10 min (plausibility), one session within
  24 hours, inside the sync window (30 days back, 5 minutes ahead), `client_id` replay.
- On read, **arithmetic only**: each duration, each start-to-start interval, their averages, the session length.
  No alert and no verdict from a number; before 37 weeks every session carries the sourced "you may be in early
  labour, contact your unit now" text whatever the numbers (NHS "Premature labour and birth").
- `GET /api/meta/labour-guidance/`: the signs of labour, when to phone (as the sources word it, no numbers), the
  preterm text, the danger signs with links to `my-symptoms` and SOS.

### 3. Birth preparedness and complication readiness plan (P3)
- `BirthPlan` (RLS; `organization` NULL = her draft before enrolment, read only by her own views under the bypass
  filtered on her account, the `EmergencyContact` pattern): planned place (a MomCare hospital -- its name copied, never
  joined -- another named facility, home, not decided), attendant, transport and its contact, money set aside
  (yes / partly / no, never an amount), a possible blood donor (compatibility not checked, said in the payload), a
  companion, the items ready (PCPNC C14 "what to bring" plus her ID card and a charged phone), danger signs read,
  **references** to her own emergency contacts (resolved on read: one home for a contact's details), other
  arrangements, her `edited_at`, and the care team's review.
- One plan per pregnancy, one draft per account. The draft joins her open pregnancy at enrolment
  (`onboard_from_join_request`), when a pregnancy is opened for a woman with an app account (`create_pregnancy`) --
  both through importlib -- and on read as a safety net. A finished episode keeps its own plan.
- `ambulance_cover`: would her SOS reach a verified NGO? The same area and `covering_ngos` routing the SOS uses
  (`emergencies.services.ambulance_cover_for`): yes / no / unknown (no district known), never any NGO data.
- Hers: `GET|PUT /api/my-birth-plan/` (PUT replaces the plan; before enrolment too). Staff:
  `GET /api/pregnancies/{id}/birth-plan/` (404 `no_birth_plan` until she writes one), `POST …/birth-plan/review/`
  (clinicians; her later edit shows as `changed_since_review`). The antenatal card prints her planned place of birth
  and whether it was reviewed (Phase 18 left that line waiting for this phase).

### 4. Family member access (P4)
- New app `modules/pregnancy/family` (label `family`): `FamilyAccessGrant` (`family.0001`) -- her account, the
  follower's account, the invited address, name, relation, optional emergency contact, the views shared, status
  pending → active → revoked (an invitation past 72 h reads `expired`). **User-keyed, no RLS** (design 4.1): every
  query filters on her account or the follower's.
- **Consent first:** the new D22 purpose `family_access` (`patients.0033`; text version `2026-12-03`) is recorded with
  her first invitation (`family_access_consent: true`) and checked on **every** family read. Withdrawing it revokes
  every grant through a new `consents.consent_changed` signal (core never imports modules; the family app connects in
  `ready()`).
- **Invitation:** a new address gets a passwordless `family_member` account (no tenant, `portal: family_app`); an
  existing family or patient account is reused and must accept signed in as itself; a staff, NGO, platform or closed
  address is 409 `address_not_available` (never says which); herself 400. At most 5 live grants. The email (agreed
  text: her first name, the views in words, never her surname or record) carries an app link
  `momcare://family-invite?invitation=…&token=…` (`mobile_app_link`; app-only accounts' links open the app). The token
  is its own type (`family/tokens.py`): Django's signed-token machinery with its own salt over the grant's id, status,
  invitation time and account -- single use, killed by a re-send or a revoke, 72 h, and the invitation's own age is
  checked too. `POST /api/family/invitations/verify/` (read-only: still valid? needs a password?) and `…/accept/` (a
  new account chooses its password here; Django's password rules; the email becomes verified), both throttled like
  the auth routes.
- **Five fixed views, nothing else** (`family/payloads.py`, built field by field under the bypass from the one woman
  an open grant names): `pregnancy_progress` (the week and trimester, or "after the birth" -- no dates),
  `appointments` (upcoming: time, place, type, in person or video -- never the link, the clinician, her reason or a
  staff note), `birth_plan` (the plan's content), `alerts` (her history in the plain words of the family email;
  **never a `mental_health` alert**, never the level, tier or who was told), `emergency` (an open case's status and
  her hospital's phone -- never her location, callback number or the crew). Endpoints: `GET /api/family/`,
  `GET /api/family/{grant}/summary/`, `GET /api/family/{grant}/{view}/`. Another account's grant, a revoked one, a
  withdrawn consent or a view not shared: 404. Her hospital's `family_access` switch off: 403 `feature_disabled`.
- **Her controls:** `GET|POST /api/my-family-access/`, `GET|PATCH …/{id}/` (views, name, relation),
  `POST …/{id}/revoke/`, `POST …/{id}/resend/`. Revoking -- by her, by withdrawing consent, or by closing her account
  (`privacy/closure.py`) -- signs a family account out everywhere (`AuthSession.REVOKED_FAMILY_ACCESS`); a patient
  account following a relative keeps her own app (the grant check alone refuses her).
- **In-app notice** `family_alert` ("‹first name›'s care team received an urgent alert …") when a High alert is
  raised or worsens to High, only to followers with the `alerts` view, only while she has both `family_access` and
  `family_alerts` consent, never for a mental-health alert, never with her surname; the Phase 7 family email is
  unchanged. The family account reads it in `/api/my-notifications/` (now open to family accounts: every row there is
  the caller's own).
- Her data export lists the access she gave; accepting notifies her (`family_invite_accepted`).

### 5. Teleconsult appointments (C10)
- `appointments.0003`: `mode` (`in_person` | `video`) on slots and appointments -- a video review is still a
  `review` -- and on the appointment `video_provider`, `video_room`, `video_terms_version`,
  `video_terms_acknowledged_at/_by`, `patient_joined_at`, `staff_joined_at`; a DB CHECK that a video appointment
  carries her acknowledgement.
- `appointments/video.py`: a provider interface with an honest no-key default. `jitsi` (default): a room of 32 random
  hex characters (128 bits; no name, id or date) on `MOMCARE_VIDEO_JITSI_BASE_URL` (`https://meet.jit.si`); while
  that is the public server every join response says `demo_service: true` with the limits (third-party server,
  anyone holding the link joins, not end-to-end encrypted by default, the first participant may be asked to sign
  in). `none`: no link, "your clinician will call you".
- Booking a video slot (hers, staff for her, a reschedule into one) needs `video_terms_acknowledged: true` per
  booking (400 `video_terms_required`); a reschedule carries the earlier acknowledgement and gets a new room. With
  `teleconsult` off, no video slot is created or offered.
- **The link leaves only through** `GET /api/appointments/{id}/join/` (the appointment's own clinician; other staff
  403 `not_your_call`) and `GET /api/my-appointments/{id}/join/` (her), from 15 minutes before the start to 30
  minutes after the end (409 `outside_join_window` with the times, `not_video`, `not_joinable`); every fetch writes
  an `appointment-video-link` audit row and the first join of each side. Never in a list, an email, a reminder or a
  notification: a video reminder says "open the app to join". No chat, no recording: messaging stays one-way.

### Also changed
- Feature switches (`core/organization/features.py`): `fetal_movements`, `contraction_timer`, `birth_plan`,
  `family_access`, `teleconsult` (depends on `appointments`), each with the same-named global app key in
  `MOMCARE_APP_FEATURE_KEYS`; gated views (and the join views by `teleconsult`) and `GATED` rows in the Phase 16
  gate test.
- Transfers: the three companion tables in `_DENORMALISED` (by pregnancy); the family grant has no organization and
  is untouched (tested). Her data export: `fetal_movements`, `contraction_sessions`, `birth_plans`, `family_access`.
- Audit PHI prefixes: `/api/my-fetal-movements`, `/api/my-contractions`, `/api/my-birth-plan`,
  `/api/my-family-access`, `/api/family` (every family read of her views).
- Notification types `family_invite_accepted`, `family_alert`, target `family_grant` (`notifications.0011`); session
  revoke reason `family_access_revoked` (`users.0013`); permissions `IsFamilyMember`, `IsFamilyViewer` (no superuser
  bypass).
- `scripts/verify_rls.py`: the three companion tables scoped 0 / own 1, a birth-plan draft reachable only through the
  bypass, `family_familyaccessgrant` without RLS by design.

## Data model

| Table | Change | RLS | Transfer |
|---|---|---|---|
| `companion_fetalmovementlog` | new; unique (pregnancy, client_id) | `organization_id` | moved |
| `companion_contractionsession` | new; unique (pregnancy, client_id); ends ≥ starts | `organization_id` | moved |
| `companion_birthplan` | new; one per pregnancy, one draft per account; pregnancy ⇒ organization | `organization_id` (NULL draft: bypass only) | moved |
| `family_familyaccessgrant` | new; one live grant per pair; not to herself | **none** (user-keyed) | not affected |
| `appointments_availabilityslot`, `appointments_appointment` | + `mode`; appointment video columns + CHECK | existing | appointments kept with sender (unchanged) |
| `patients_patientconsent(event)`, `organization_notification`, `users_authsession` | choice lists widened | existing | — |

## Endpoints

| Method | Path | Who |
|---|---|---|
| GET, POST | `/api/my-fetal-movements/` | her (enrolled, 24 w – birth) |
| GET, POST | `/api/my-contractions/` | her (enrolled, until birth) |
| GET, PUT | `/api/my-birth-plan/` | her (before enrolment too) |
| GET | `/api/meta/fetal-movement-guidance/`, `/api/meta/labour-guidance/` | any signed-in account |
| GET | `/api/pregnancies/{id}/fetal-movements/`, `…/contraction-sessions/`, `…/birth-plan/` | hospital staff |
| POST | `/api/pregnancies/{id}/birth-plan/review/` | clinicians |
| GET, POST | `/api/my-family-access/`; GET, PATCH `…/{id}/`; POST `…/{id}/revoke/`, `…/{id}/resend/` | her |
| POST | `/api/family/invitations/verify/`, `/api/family/invitations/accept/` | anyone with the link (throttled) |
| GET | `/api/family/`, `/api/family/{grant}/summary/`, `/api/family/{grant}/{view}/` | the follower (family member or patient) |
| GET | `/api/appointments/{id}/join/` | the appointment's own clinician |
| GET | `/api/my-appointments/{id}/join/` | her |
| (changed) | slots and appointments (`mode`, `join_window`; video booking terms), `my-consents` (+`family_access`), `my-notifications` (family accounts), antenatal card (birth plan line), her data export, account closure, appointment reminders | — |

Postman: web `Birth Plan & Companion Logs` (4), `Appointments` (+ Create Video Slot, Get Join Link); mobile
`My Baby's Movements` (4), `My Contractions` (3), `My Birth Plan` (2), `My Family Access` (6), `Family — Access` (7, the
family app), `My Appointments` (+ Book Video Appointment, Get My Join Link), and the List Available Slots description.
`My Data` and `My Sessions` stay last. `chain_ids.py` saves `my_family_grant_id`; the runner runs the web folder as
the provider, `Get Join Link` as the provider and `Family — Access` as the seed's family member. The seed adds her
`family_access` consent, a birth plan, her husband following her with two views (`family@apicheck.test`), a pending
invitation to a passwordless account with its token, a free video slot, a video call ten minutes ahead, and the
client times the app would send.

## Builder's calls

1. **Postman folder names follow the master design** (`My Baby's Movements`, `My Family Access`, `Family — Access`)
   rather than the brief's shorthand; teleconsult requests sit in the existing `Appointments` / `My Appointments`
   folders. The web staff reads have their own folder, `Birth Plan & Companion Logs` (no web `Pregnancies` folder
   exists).
2. **The movement log answers "less than usual" and "none" alike**: both are the PCPNC C7 / NHS emergency sign, so
   both file `reduced_fetal_movement` (High). No other pattern exists to soften it.
3. **Gestation is counted on the session's own day**; a session that started before 24+0 is `too_early` even if it is
   submitted after; **unknown dating never blocks** (a reduction must always be reportable).
4. **Movement log and contraction timer stop at the birth** (409 `postnatal_phase`); the master design calls the
   movement log antenatal-only (X1).
5. **Her count is stored and shown back, never compared** (`movements_counted` 0–1000; no sourced number exists to
   compare it with, §7).
6. **No numeric "come in now" rule** in the labour guidance: the NHS/ACOG wording could not be transcribed from the
   sources here (no network), and an invented number would be a clinical rule without a source. Plausibility limits
   (ours, not clinical): a contraction 1 s–10 min, ≤ 200 per session, a session ≤ 24 h, a movement session ≤ 720 min.
7. **Preterm text on every session before 37 weeks**, whatever the numbers -- deciding "regular" would need a number.
8. **Birth plan PUT replaces the whole plan** (fields left out go back to their defaults); one plan per pregnancy and
   one draft per account; a finished episode keeps its own.
9. **The planned hospital's name is copied** (she may plan a birth at a hospital her session cannot read; Phase 11
   rule: never join across the boundary); only an approved, active hospital from the directory is accepted.
10. **Emergency contacts are referenced by id**, resolved on read, so a changed or removed contact is never stale;
    another woman's contact is 400.
11. **The birth plan is clinicians' to review, everyone's to read** (staff); `changed_since_review` uses her own
    `edited_at`, because a review save also moves `updated_at`.
12. **`ambulance_cover` is yes / no / unknown only** -- never the NGO's name or number -- and unknown without a
    district, never "no".
13. **The family account is created at invitation**, not at acceptance (the design says `family_user` null until
    accepted): the token is bound to the account, a refused address is refused at once, and nothing is readable
    until the grant is `active`.
14. **An existing account with a password accepts signed in as itself**, never by the link alone (the link proves the
    address, not who holds the phone); a new account sets its password with the link. A verify endpoint (an
    addition) tells the app which form to show, like `verify-reset-token`.
15. **409 `address_not_available` never says why** (staff, NGO, platform or closed), to tell her as little as possible
    about other people's accounts.
16. **At most 5 live grants** (`MOMCARE_FAMILY_MAX_GRANTS`), the emergency-contact limit's size.
17. **Invitations before enrolment are allowed** (no D18 rule names family access); views without data read empty
    (`stage: not_enrolled`).
18. **The alert level is not shown to family** (it reads as her risk level, which family never sees); her alert
    history uses the third-person plain words of the family email, plus a status sentence.
19. **No dates in `pregnancy_progress`** (no EDD): the design names "the week or after the birth" only.
20. **A view whose hospital feature is off** (appointments, birth plan) reads `{available: false}` inside the summary
    rather than failing it; `family_access` itself off is 403 for every family read.
21. **Revoking signs a family account out everywhere**, even if it follows another woman (they sign in again); a
    patient follower keeps her own app.
22. **The family account's feed is `/api/my-notifications/`** (opened to `family_member`): every row is the caller's
    own, so no new endpoint was needed.
23. **The family notice goes out on raise and on worsening to High** (both are "a High alert was raised" for the
    family), with both consents, the `alerts` view and the hospital switch.
24. **Video is a `mode`, not an appointment type**; the acknowledgement is stored on the appointment (version, time,
    who -- her, or the staff member who booked for her and confirmed she agreed), and a reschedule carries it.
25. **The join link is for the appointment's own clinician**, not any staff member; `completed` appointments stay
    joinable inside the window (a dropped call), cancelled / moved / no-show ones are not.
26. **Each link fetch is audited under its own resource** (`appointment-video-link`), and the first join of each side
    is stamped; the link itself is never logged.
27. **The video terms wording lives in the app** (like consent texts); the backend keeps only the version list
    (`MOMCARE_VIDEO_TERMS_VERSIONS`).
28. **Withdrawal reaches modules through a core signal** (`consent_changed`), so core still never imports modules.
29. **Reading the follower's or a pre-enrolment woman's account happens inside the bypass** (revoke, accept, re-send,
    the plan's contacts and ambulance cover): such an account has no tenant, so a hospital session drops the row --
    found by the restricted API check, not by the BYPASSRLS test role (fix commit `bde2f0b`).

## Deferred / not built in this phase

- **Weekly content and Urdu audio** (P5): Phase 20, as the brief says.
- **A numeric labour rule** ("come in when …"): only once the NHS/ACOG wording is transcribed from the source and
  reviewed; the guidance is text without numbers until then.
- **The video-call terms text** in the app (the backend stores which version she acknowledged) and a self-hosted or
  contracted video service (configuration; DEPLOY.md).
- **A web page for the family invitation** (the link opens the app; with app links off the email carries the code).
- **A family member leaving a grant themselves**, and a family account's own data export / closure.
- **SMS or push for the family notice** (in-app only; push/SMS stay unregistered stubs, Phase 7).
- **Offline batches for the movement log** (`sync.apply_batch`): single items with `client_id` replay are built; the
  app has no batch endpoint yet.
- **Urdu review** of the new guidance text (our translation, unreviewed, as in the danger-sign catalogue).
- Web/app UI (frontend repositories).

## Clinical sources and licences

(No network to WHO, RCOG, NHS, ACOG, JHPIEGO or Jitsi from the build environment: the references come from the master
design's source register and the builder's knowledge, listed for the obstetric review's source check. Every sentence
served is our own wording.)

- **WHO** -- *Recommendations on antenatal care for a positive pregnancy experience* (2016), rec. **B.2.1**: daily
  fetal-movement counting (count-to-ten charts) only in the context of rigorous research -- why there is no limit.
  CC BY-NC-SA 3.0 IGO: cited, our wording.
- **RCOG** Green-top Guideline No. 57, *Reduced Fetal Movements* (2011): awareness of her baby's own pattern, report a
  reduction at once; from 24 weeks. Cited, our wording.
- **NHS** (nhs.uk, Open Government Licence v3): "Your baby's movements" (no set number; do not wait until the next
  day; do not use a home Doppler), "Signs that labour has begun", "Premature labour and birth" (before 37 weeks:
  contact the unit now). Paraphrased.
- **ACOG** patient FAQ "How to tell when labor begins" (true vs practice contractions). Cited, our wording.
- **JHPIEGO/MNH**, *Birth Preparedness and Complication Readiness: a matrix of shared responsibility* (2001, rev.
  2004) and **WHO PCPNC** 3rd ed. (2015) **C14** "Develop a birth and emergency plan" (place, attendant, transport,
  money, blood donor, companion, items to bring, danger signs). Cited, our wording.
- **WHO** preterm definition: < 37 completed weeks.
- **Jitsi Meet** (Apache 2.0); meet.jit.si service terms (since 2023: sign-in for the first participant, limited
  embedding) -- to re-check before any use beyond demos.
- **Not reviewed by an obstetrician:** the 24-week start of the log, treating "less than usual" and "none" alike as
  High, the preterm text on every session before 37 weeks, the plausibility limits, the birth-plan item list.

## Fault injection (each protection removed, its test seen failing, restored and passing)

A script in the build scratchpad applied each edit, ran the named test, restored the file and ran it again:

1. `revoke` reading the follower's account outside the bypass → `test_invite_accept_read_resend_and_revoke_under_the_restricted_role`.
2. `accept` loading her account after the bypass → the same test (it first **passed for the wrong reason**: a tenant
   variable left by her earlier request in the shared test transaction let the lazy read through; the test now
   forgets the previous request's tenant before each call, as production's per-request transactions do).
3. Family reads without her `family_access` consent → `test_withdrawn_consent_alone_closes_every_view`.
4. A grant looked up without the viewer filter → `test_cross_woman_and_cross_hospital_grants_are_404`.
5. A mental-health alert listed to family; 6. the alert level added; 7. her appointment reason added →
   `test_every_family_payload_holds_only_the_agreed_fields` (each).
8. A view she did not share served → `test_a_view_she_did_not_share_is_not_found`.
9. The family notice for a mental-health alert → `test_a_high_alert_tells_followers_…` (it **passed at first**: the
   mental-health case ran before her `family_alerts` consent existed; reordered); 10. without `family_alerts` → same.
11. The consent signal disconnected → `test_withdrawing_her_consent_revokes_every_grant`.
12. Closure not revoking → `test_closing_her_account_revokes_her_grants`.
13. Revoke not ending sessions → `test_revoking_ends_access_and_signs_the_family_account_out`.
14. A staff address accepted as a family account → `test_addresses_that_cannot_be_used`.
15. An old invitation revived by a fresh token → `test_an_expired_tampered_or_resent_link_is_refused` (this protection
    was added because the test found the bug).
16. A reduced log filing no danger sign; 17. a replay not recognised (both layers: the early lookup and the lost-race
    branch) → `test_a_reduced_movement_log_raises_exactly_one_high_symptom_alert`.
18. The log open before 24 weeks; 19. companions kept after the birth →
    `test_the_log_starts_at_24_weeks_and_ends_at_the_birth` (it failed just after midnight before the fix to the test:
    the session's day counts).
20. Another woman's contact accepted in a plan → `test_a_planned_momcare_hospital_keeps_its_name_…`.
21. The staff birth-plan view unscoped (both layers) → `test_her_plan_written_read_by_her_care_team_and_reviewed`.
22. A join outside the window; 23. any staff member getting the clinician's link →
    `test_the_link_opens_only_inside_its_window_for_her_and_her_own_clinician`.
24. A video booking without her acknowledgement → `test_booking_a_video_slot_needs_her_acknowledgement_…`.
25. The join view not gated by `teleconsult` → the Phase 16 gate test (`GATED`).

## Verification

- **Tests added: 82** -- `companion/tests/test_phase19_companion.py` (43: one High alert from a reduced log and none
  from a replay or as-usual log, the 24-week and birth bounds, 9 refused logs, enrolment and her own rows, staff read
  and 404 across hospitals, contraction arithmetic and no alert, the preterm text, 7 refused sessions, the birth plan
  written / read / reviewed / replaced, 8 refused plans, the copied hospital name and another woman's contact, a
  draft joining a new pregnancy and joining at enrolment from her join request, ambulance cover yes/no/unknown, the
  sourced meta, her data export, fixed list query counts, the antenatal card line, an ended pregnancy refused),
  `family/tests/test_phase19_family.py` (19: consent before the first invitation, the passwordless account and the
  app link with no surname, accepting and signing in to `family_app`, single-use / tampered / re-sent / expired links,
  refused addresses and limits, an existing patient account accepting signed in, **key absence on every family
  payload** with her surname / national ID / MRN / ids / the video room / staff notes absent, a view not shared 404,
  cross-woman and cross-hospital 404, **every GET route of the API swept as a family session with her ids in the
  path: no response carries her identifiers or a reading**, revocation signing out, consent withdrawal, account
  closure, the hospital switch, the family notice and its two consents and mental-health exclusion, her data export,
  the payload builder reading only her, an invite from her emergency contact, password rules),
  `family/tests/test_phase19_under_rls.py` (2, as a NOBYPASSRLS role), `appointments/tests/test_phase19_teleconsult.py`
  (8), `transfers/tests/test_phase19_transfer.py` (1), and 9 rows in the Phase 16 gate table.
- Existing tests changed only where a pinned fact changed: the consent purposes (+`family_access`, 5 → 6) and the
  seed's login set (+`family_member`, with the new ids held across two seed runs).
- `uv run pytest -q -p no:cacheprovider --create-db`: **3406 passed, 5 skipped** (Phase 18: 3324 passed, 5 skipped).
- `uv run ruff check .`: all checks passed; `ruff format` on the changed files; `uv run mypy momcare_platform`: no
  issues; `uv run lint-imports`: 2 contracts kept; `makemigrations --check --dry-run`: no changes;
  `manage.py spectacular --validate --fail-on-warn`: 0 warnings.
- `uv run python scripts/verify_rls.py --fresh`: all checks passed (125 OK; Phase 18: 120), including `companion_fetalmovementlog`,
  `companion_contractionsession`, `companion_birthplan` (unscoped 0, own 1), the birth-plan draft hidden from a hospital
  session and reachable by the bypass, and `family_familyaccessgrant` without RLS by design.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role): its **first run found
  the two RLS bugs** of builder's call 29 (Revoke Family Access and Accept Family Invitation 500); after the fix
  **558 ok, 29 4xx (the documented set, none new), ERR only the three AI-without-key 503s, no traceback**; every new
  request 2xx (web Birth Plan & Companion Logs 4, Create Video Slot, Get Join Link; mobile My Baby's Movements 4, My
  Contractions 3, My Birth Plan 2, My Family Access 6, Family — Access 7, Book Video Appointment, Get My Join Link).
  A run just after midnight answered Log Movements with 409 `too_early`: the seed's mother is exactly 24+0 and the
  seed sent a session from the evening before (23+6) -- the rule working; the seed now sends a time from today, and the
  final run (after the last commit) is the result above.
- Against a running server on the API-check database as the restricted role (`exercise19.py` in the build
  scratchpad): the family login answers `portal: family_app` with no organization; a "none" movement log → 201,
  danger sign filed, the "do not wait until tomorrow" advice; its replay → 200 `duplicate`, the same id; the staff
  list shows the log with its alert; three contractions → durations 50 s, intervals 360 s, `before_37_weeks: true`
  with the preterm text; the staff birth plan → planned at the hospital, `ambulance_cover: null` (no district),
  reviewed; the family summary holds exactly the two shared views, the alert history in plain words; a view not
  shared → 404, her readings → 403, `my-alerts` → 403; a video join six days ahead → 409 `outside_join_window` with
  its times; the one starting in ten minutes → 200, `jitsi`, `demo_service: true`, a meet.jit.si link.
- Fault injection: the 25 protections above.
- Not verified here: the live meet.jit.si behaviour (no network) and the app's handling of the family-invite link.
