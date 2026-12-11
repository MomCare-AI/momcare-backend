# Phase 21: NGO field work and the community referral loop

**Date:** 2026-12-04 · **Status:** In review · **Branch:** `feat/phase-21-ngo-field` (stacked on
`feat/phase-20-content-support`)
**Master design:** `2026-12-03-phases-16-23-design.md` §0–§4 (X4 the field worker role, X5 the NGO-side consent
store, X7 the offline sync helper, X9 derived on read, X13 the tenancy checklist, 4.1 the new tables' tenancy, 4.2 the
transfer decision), §5 (N1 field worker and offline home visits, N2 community referral with a closed loop, N8 feedback
surveys), §6 "Phase 21", §7, §8, §9. Roadmap tracker row 21. Plan: this document.

## Goal

Give an NGO's community health workers an app of their own -- an offline-first register of the women they serve,
home visits with a checklist, danger-sign checks from the existing catalogue and simple screenings, a GPS check-in --
and close the loop from the community to a hospital: a referral the hospital receives through its normal onboarding
form, with only the outcome ("received / enrolled / not enrolled / did not attend") travelling back. Add short
feedback surveys the women answer anonymously. All three items were built; the cut line (surveys) was not needed.

Throughout, the hard data rule holds: **an NGO session reads zero rows of every hospital table** (including the one
new hospital-side table), and the NGO holds only what its own people collected. Nothing an NGO measures becomes a
hospital reading.

## What was built

### 1. The field worker (N1, X4)
- The `ngo_field_worker` role seeded in Phase 16 is now used: the NGO admin invites one through `POST
  /api/ngo/members/` (`role: ngo_field_worker`; `services.MEMBER_ROLES`), passwordless as ever. Its account is
  app-only (`opens_app`), so the invitation (`ngo_field_worker_invitation`, a new overridable template with a required
  `{links}`) opens the field app with the 72 h single-use token, the NGO reset page underneath (the password-reset
  pattern). It signs in with the normal login (portal `ngo_field_app`, token claim `ngo_id`).
- **It reaches only `/api/ngo/field/…`.** Those views are `IsNgoFieldStaff` (field worker, coordinator, admin);
  every NGO portal view stays `IsNgoMember` (admin, coordinator). A test walks the URL resolver for every
  `/api/ngo/…` route outside the field app and tries GET/POST/PATCH/DELETE as a field worker: every one is 403 or 405.

### 2. The community register and its consent (N1, X5) -- `modules/pregnancy/community` (label `community`)
- **`CommunityMember`**: the NGO's own record of a woman -- name, phone, area (country, province, district from the
  Phase 1 geo tables, village text), approximate age or date of birth, the **self-reported** month she expects the
  birth (never pregnancy dating), the assigned worker, her home's coordinates (only with consent), and her app account
  (linked only by her). Editable with `base_updated_at` (X7): a stale edit is a conflict answered with the server's
  copy (the sync's `conflict`, the portal's 409).
- **`CommunityConsent`** (current answer) + append-only **`CommunityConsentEvent`**, the `PatientConsent` shape in the
  NGO's tenant. Purposes: `community_outreach` (the NGO may keep her details and record its visits) and
  `home_location`. Never asked = no. Methods: verbal / signed / thumbprint (the worker records it) or `app` (her own,
  in her app). Wording versions: `MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS` (the wording ships in the apps).
- **A woman is registered only together with her `community_outreach` consent**, in one transaction; her home's
  coordinates are stored only with `home_location` too. **Withdrawing `community_outreach` de-identifies her**: name,
  phone, village, date of birth, home location, app link and link code are cleared, and every visit's notes and
  check-in point (`deidentified_at`); her area, approximate age, expected month, visit dates, danger-sign codes,
  outcomes and screening values stay for programme counts; a referral the hospital has not received is cancelled and
  its summary stripped of who she is; her open NGO tasks are cancelled. Withdrawing `home_location` clears the
  coordinates.
- **Linking her app**: the worker asks for a six-digit code (`POST /api/ngo/field/members/{id}/link-code/`; only its
  HMAC is stored, 15 minutes, single use); she enters it in her app (`POST /api/my-community/link/`, throttled like
  sign-in). The NGO sees `app_linked: true`, never which account.

### 3. Checklists, home visits and screenings (N1)
- **`VisitChecklist`**: versioned, written by the NGO admin (`/api/ngo/visit-checklists/`): items yes/no, choice,
  number (min/max/unit), short text, each with an optional `source`. A draft is edited in place; publishing freezes
  it and retires the name's previous version; a change is a new version. **No checklist is seeded** -- its questions
  are the NGO's.
- **`HomeVisit`** (immutable once synced, by a database trigger): the worker, `visited_at`, the GPS/manual check-in
  (latitude, longitude, accuracy, time), the straight-line distance from her registered home and a `far_from_home`
  flag over 500 m (never a refusal), the checklist version and its answers (checked against it), the phase (antenatal
  or postnatal), the danger signs, the outcome (none / advice / referral), notes, `corrects`.
- **Danger signs are the existing catalogue's codes** (`symptoms/catalogue.py`, WHO PCPNC; antenatal, or postnatal +
  newborn after the birth). The sync answer carries the field advice for the worst sign (`FIELD_ADVICE`, our wording
  of PCPNC C15's two instructions, English + Urdu): emergency = "Go to the hospital now ... call an ambulance". **No
  hospital alert is raised** (the NGO is not the hospital). An emergency or urgent sign **without a referral** opens a
  coordinator task (below).
- **`ScreeningResult`** (immutable): BP, heart rate, temperature, point-of-care Hb, glucose with its context, checked
  against `VITAL_LIMITS` like any typed reading, and levelled by **`momcare_model.safety_net.evaluate()` with the
  platform rules only** (no hospital bounds, no risk model), with the rules and sources it crossed. The sync answer adds
  a suggested referral (High → "Refer today" / urgent, Medium → "Refer" / routine), which a person acts on. **A
  screening never becomes a `VitalReading`.**

### 4. The offline sync (X7) -- the first user of `core/common/sync.py`
- `GET /api/ngo/field/bootstrap/`: the caller and their NGO, their women (with consent states and last visit), the
  published checklists, the danger-sign lists, the field advice, the safety net's platform table (to level a screening
  offline), content hashes of both (`versions`), the consent wording versions, their open tasks, the open surveys, the
  hospitals accepting referrals, the limits, and `server_time`.
- `POST /api/ngo/field/sync/`: ≤ 100 items, ≤ 1 MB after decompression, gzip accepted, each item in its own
  savepoint; item types `member` (register / edit), `consent`, `visit` (with a nested `screening` and, for outcome
  `referral`, the `referral`), `screening`, `referral`, `survey_response`. A woman registered earlier -- in the same
  batch or before -- is named by her `member_client_id`. Every item answers `created | duplicate | rejected |
  conflict`; a replay finds the stored row by (NGO, author, `client_id`) and answers `duplicate` with the same `data`
  (a visit's advice). A visit's nested screening and referral take client ids **derived** from the visit's (uuid5), so a
  replayed visit never makes them twice. A refused item keeps nothing (its whole savepoint rolls back), so a visit whose
  referral is refused is resent whole. Client times: 30 days back to 5 minutes ahead.
- `GET /api/ngo/field/changes/?since=`: her women changed since (and the ids reassigned away), checklists, the
  referrals' statuses, my tasks, surveys.
- (11 Dec) Every `server_time` (bootstrap, sync, changes) is 2 minutes in the past (`SYNC_OVERLAP`): a row's
  `updated_at` is stamped before its request commits, so a `changes` call in that gap skipped it for good. The app
  receives a few rows twice; they are full copies, replaced by id. A body that is not storable JSON (a lone surrogate,
  very deep nesting) is a 400; a well-formed but impossible date in an item rejects that item only. A `member` or
  `consent` replay answers `duplicate` before any check. Check-in coordinates are rounded to 6 decimals.
- `ItemResult` gained a `data` field for what the app shows for a stored item.

### 5. Community referral with a closed loop (N2)
- **`CommunityReferral`**: the NGO, the woman, the receiving hospital and (optional) branch, urgency (never below the
  worst danger sign: an emergency sign makes an emergency referral), reasons (danger signs, screening values out of
  range, routine booking), a note, the **frozen summary** (her name, phone, age, date of birth, area, expected month,
  the danger signs, the NGO's own screening labelled "Measured by ‹NGO› on ‹date›. Not a hospital reading: please
  measure again.", the NGO's name and phone), **her acknowledgement for this referral** (time, text version, method),
  the status sent → received → contacted → enrolled | not_enrolled | did_not_attend | closed (+ cancelled by the NGO),
  an outcome **category** from a fixed list, and the dates. Copied names (`ngo_name`, `hospital_name`, `location_name`,
  `sent_by_name`) so neither side joins the other's tenant. One open referral per woman per hospital (partial unique
  index). **`CommunityReferralEvent`** (append-only): both sides read them; the actor's name only on its own side.
  **`CommunityReferralLink`** (hospital-only, append-only): which patient a referral became.
- NGO side: `GET|POST /api/ngo/referrals/`, `GET …/{id}/`, `POST …/{id}/cancel/` (portal), the field app's
  `referral` sync item or a visit with outcome `referral`, `GET /api/ngo/field/referrals/…`. The hospital picker
  `GET /api/ngo/hospitals/?purpose=referral` (and `/api/ngo/field/hospitals/`) lists only hospitals with
  `community_referrals` on.
- Hospital side (`/api/community-referrals/`, gated by the new `community_referrals` feature switch): list (`?status=open`
  or one status, `?urgency=`), detail (summary, events, the onboarding form's identity-only `prefill`), `acknowledge`
  (received), `outcome` (contacted / not_enrolled / did_not_attend / closed with a category; no free text). Reach: the
  hospital admin all; other staff the referrals for a branch they work at and those naming no branch; working one is
  the hospital admin's or a care manager's (clinicians read).
- **Closing the loop through onboarding**: `POST /api/patients/` with `community_referral` (beside `join_request`;
  both allowed). The view resolves it inside the caller's hospital (another hospital's is 404, a decided one 409), and
  the onboarding and `referrals.mark_enrolled()` run in one transaction (core reaches the module through
  `importlib`), so a referral decided meanwhile undoes the onboarding. The NGO reads "Enrolled at ‹hospital› on
  ‹date›".
- **Not an alert**: a notification `community_referral_received` to the hospital admins and the target branch's care
  managers (every care manager when no branch was named), text naming the NGO and urgency, never her; the NGO's admins
  and coordinators get `community_referral_updated` for each hospital step; `dashboard-kpis` gains
  `community_referrals_pending` (`null` when the switch is off). `did_not_attend` opens a follow-up task for the NGO.

### 6. NGO tasks beyond bands (§1.2 gap 4, first step)
`NgoTask.device` became nullable and a task names **exactly one subject** (CHECK): a band or a woman in the register
(`community_member`, plus `referral` for a referral follow-up). Two new types, opened when a person must act (X9, no
sweep): `referral_follow_up` (the hospital answered did_not_attend; assigned to her worker) and
`danger_sign_follow_up` (an emergency/urgent sign at a home visit with no referral sent; unassigned, due in 2 h for an
emergency, a day otherwise). One open task per woman and type. The task payload gains `subject` and
`community_member`; `band_id`/`band_serial` are null for a woman's task. Phase 22 adds supplies and training records.

### 7. Feedback surveys (N8) -- `modules/pregnancy/outreach`
- **`Survey`**: title, description, questions (rating 1–5, yes/no, one choice, short text ≤ 500), draft → open →
  closed; questions are editable as a draft and **frozen once open** (that is its version); audience every member of
  the register or one programme's beneficiaries. `/api/ngo/surveys/…` (admin writes; coordinators read).
- **`SurveyResponse`** (append-only): **anonymous to the NGO** -- no identity stored, only `respondent_key`, an HMAC
  (the server's secret) of the survey and her record, which stops a second answer and differs per survey. Her app
  (`/api/my-surveys/`, once her record is linked) or the field app (`survey_response` item).
- **Results** (`…/results/`): counts per answer with the NGO reports' rule (1–4 people shown as "<5"), a rating's mean
  only over 5+ answers, **free text to the NGO admin only** (null for a coordinator), never in a donor report.

### 8. Everything else the phase had to touch (design §8)
- Feature switch `community_referrals` (hospital, switchable, default on); app rollout keys `community_link`,
  `surveys` (no hospital switch: NGO features).
- Notification types `community_referral_received` / `community_referral_updated`, target `community_referral`.
- Her data export gains `community_records` (her linked NGO records as her app shows them); closing her account
  unlinks them (`community_records_unlinked`).
- Transfer: `CommunityReferralLink` is **kept with the sender** (the record of the referral that hospital received;
  the NGO keeps reading "enrolled").
- `scripts/verify_rls.py`, `seed_api_check`, both Postman collections, the API-check runner's role map, CLAUDE.md,
  DEPLOY.md, the roadmap row.

## Data model and tenancy

```
CommunityMember, CommunityConsent, CommunityConsentEvent (append-only), VisitChecklist, HomeVisit (immutable except
  de-identification), ScreeningResult (append-only)                        → ngo  (app.current_ngo_id)
CommunityReferral                                                          → ngo OR to_organization
CommunityReferralEvent (append-only)                                       → via its referral
CommunityReferralLink (append-only)                                        → organization (hospital-only)
Survey, SurveyResponse (append-only)                                       → ngo
NgoTask (existing)                                                         → ngo ; subject = device XOR community_member
```

RLS fail-closed in the creating migrations (`community.0002`, `outreach.0004`), settings read through scalar
subqueries. Her app reads her linked records under the bypass, **always filtered on her account**.

## Endpoints

| Who | Endpoint |
|---|---|
| Field app (`IsNgoFieldStaff`) | `GET /api/ngo/field/bootstrap/`, `POST /api/ngo/field/sync/`, `GET /api/ngo/field/changes/?since=`, `POST /api/ngo/field/members/{id}/link-code/`, `GET /api/ngo/field/referrals/`, `GET …/{id}/`, `GET /api/ngo/field/hospitals/` |
| NGO portal (`IsNgoMember`; admin writes checklists and surveys) | `GET /api/ngo/community-members/`, `GET|PATCH …/{id}/`, `POST …/{id}/assign/`, `POST …/{id}/consent/`; `GET /api/ngo/home-visits/`, `GET …/{id}/`; `GET|POST /api/ngo/visit-checklists/`, `GET|PATCH …/{id}/`, `POST …/{id}/publish|retire/`; `GET|POST /api/ngo/referrals/`, `GET …/{id}/`, `POST …/{id}/cancel/`; `GET /api/ngo/hospitals/?purpose=referral`; `GET|POST /api/ngo/surveys/`, `GET|PATCH …/{id}/`, `POST …/{id}/open|close/`, `GET …/{id}/results/`; `POST /api/ngo/members/` accepts `ngo_field_worker` |
| Hospital (feature `community_referrals`) | `GET /api/community-referrals/`, `GET …/{id}/`, `POST …/{id}/acknowledge/`, `POST …/{id}/outcome/`; `POST /api/patients/` with `community_referral`; `dashboard-kpis.community_referrals_pending` |
| Her app (`IsPatient`) | `GET /api/my-community/`, `POST /api/my-community/link/`, `PUT /api/my-community/{id}/consent/`, `GET /api/my-surveys/`, `POST /api/my-surveys/{id}/responses/` |

## Builder's calls

1. **A separate consent text-version setting** (`MOMCARE_COMMUNITY_CONSENT_TEXT_VERSIONS`) rather than adding the
   NGO purposes to `MOMCARE_CONSENT_TEXT_VERSIONS`: that list drives her hospital record's `my-consents`, the app
   config and the content console's consent kind, and a community member may have no account and no hospital.
2. **Two NGO-side purposes**, `community_outreach` and `home_location`: her home's coordinates are more than "keep my
   name and visit me", and never-asked = no would otherwise be impossible for them.
3. **Registration needs the consent in the same item**: no way to store her name first and ask later.
4. **Withdrawal de-identifies in place** (the row stays, the identity goes) and **cannot be reversed**: granting again
   on a de-identified record is 409; the worker registers her again. What is kept (area, approximate age, expected
   month, visit dates, sign codes, outcomes, screening values) is what the design's "programme counts" need and
   identifies nobody without the cleared fields.
5. **A referral the hospital already received is not recalled** by a withdrawal: it was sent with her own
   per-referral acknowledgement and she deals with the hospital directly; the NGO's view of it hides her identity.
   An unreceived one is cancelled and stripped.
6. **The far-from-home flag is 500 m straight-line** (the master design's figure) and only a flag: rural GPS is often
   poor and easily spoofed, so refusing a visit on it would lose real visits.
7. **No gestational age for home screening**: a self-reported month is not dating, so the safety net runs with
   `gestational_weeks=None`, which uses its more sensitive Hb line (11.0 g/dL, documented in `safety_net.py`).
8. **Suggested referral from the screening level** (High → urgent "Refer today", Medium → routine "Refer"): a mapping
   of the existing levels for a person to act on, never an automatic send (the N5 wording, used here for home visits
   too). Not reviewed by an obstetrician.
9. **The field advice is our own wording** of PCPNC C15's two instructions, phrased for a worker at her side; the
   catalogue's patient advice ("your care team has been told") would be false in the field. Urdu unreviewed.
10. **An emergency/urgent sign without a referral opens an NGO task**, not an alert: the design says referrals and NGO
    screenings raise no hospital alert, and the woman may have refused or there may be no hospital in reach; a
    coordinator must still look.
11. **A rejected visit keeps nothing**: if its referral is refused (no acknowledgement, hospital not accepting), the
    whole item is rejected and the app resends it corrected -- rather than storing a visit whose outcome says
    "referral" with none sent.
12. **Nested rows take derived client ids** (uuid5 of the visit's), so a replayed visit is idempotent all the way down.
13. **An applied member edit answers `created`** (stored), a replayed one `duplicate` (the X7 status set has no
    "updated"); the last applied edit's client id is kept on the member so its replay is not a conflict with itself.
14. **The field app lists "my women"** (assigned to me or registered by me) for every role; coordinators/admins may
    still record a visit for any woman of their NGO through sync.
15. **Hospital reach by branch**: the admin sees all; other staff the referrals for their branches plus those naming
    none (someone must see an unbranched one); acknowledge/outcome are the admin's or a care manager's (the design's
    "hospital_admin, care_manager; clinicians read").
16. **A fixed outcome-category list** (not_enrolled: declined_by_her, not_pregnant, already_registered,
    outside_catchment, other; did_not_attend: could_not_reach, did_not_come; closed: duplicate, referred_elsewhere,
    moved_away, other): no free text travels back, since it could carry clinical detail. `contacted` takes no reason.
    `closed` is the hospital closing it for another reason; enrolment is only through onboarding.
17. **Reading a referral does not mark it received** (GET is safe); `acknowledge` does.
18. **The onboarding pre-fill is identity only** (first/last name split from her name at the first space, phone, date
    of birth): the NGO's screening values are never offered to the form.
19. **One open referral per woman per hospital** (partial unique index): a send from the visit and from the portal
    must not reach the hospital twice; another hospital may get its own.
20. **`?purpose=referral` on the existing hospital picker** rather than changing it: the band-loan picker keeps listing
    every approved hospital.
21. **The hospital is notified, the field worker is not**: a field worker has no notification feed (the NGO feed is
    `IsNgoMember`); referral status changes reach the app through `changes`, and the NGO's admins and coordinators get
    the notification.
22. **NgoTask's second subject now** (device XOR community member), the smallest step of Phase 22's generalisation the
    referral loop needs; Phase 22 adds its two other subjects.
23. **Survey anonymity by a per-survey HMAC**, not a stored respondent: the design's "respondent stored only to stop
    duplicates and never shown" is met without storing the respondent at all. The channel (app / field worker) is
    kept; the worker and the time are not shown in results.
24. **Survey versioning = frozen on open** (one table, no version rows): every answer was given to exactly the
    questions the survey has.
25. **A programme survey's audience is the programme's current beneficiaries through her linked app account** (how a
    beneficiary is known in Phase 10B); a woman without a linked account is in the "all members" audience only.
26. **A village takes the address-line rule** (letters, digits, `, . # / & ' ( ) -`), not the city rule: Punjab's
    villages are numbered ("Chak 12 GB").
27. **The six-digit link code**: HMAC stored, 15 minutes (`DJANGO_MOMCARE_COMMUNITY_LINK_CODE_MINUTES`), single use,
    unique among live codes of every NGO, the endpoint throttled like sign-in: six digits are guessable at scale.
28. **Postman folder names**: the orchestration brief's `NGO — Field Workers` (invite/list field workers) and `NGO —
    Feedback` (the design said `NGO — Surveys`), with the design's `NGO — Community Members`, `NGO — Home Visits`,
    `NGO — Visit Checklists`, `NGO — Referrals`, web `Community Referrals`, and mobile `NGO Field — Sync`, `NGO Field
    — Members`, `NGO Field — Referrals`, `My Community`, `My Surveys`.
29. **No `distribution` sync item yet**: it belongs to Phase 22's supplies; the sync answers it as an unknown type.
30. **`members_removed` in changes** lists the ids of the NGO's women changed since `since` that are no longer the
    caller's (ids only, same NGO), so the app can drop a woman reassigned away.

## Deferred / not built in this phase

- **Camp screening, supplies, ambulance GPS, crew rota, donor report** -- Phase 22 (with the `distribution` sync item
  and NgoTask's supply / training subjects).
- **A coordinator opening an NGO emergency from an emergency referral** (design N1's "Phase 22, N4" note).
- **Field-worker notifications**: no feed for the field app; the app reads referral status through `changes`.
- **A seeded checklist** -- none: its questions would be clinical content the NGO owns (and must source).
- **Partial sync of large registers** (paging the bootstrap for an NGO coordinator with thousands of women): the
  bootstrap lists "my women" only, so a worker's list is small; paging is deferred until a real register needs it.
- **SMS link codes / her consent by SMS**: no SMS channel (D12).
- **A field-worker-facing Urdu checklist editor**: items carry an optional `label_ur`; translation is the NGO's.
- **Real-world GPS accuracy and spoofing** were not measured; the flag is a builder's call (above).

## Sources and licences

- Danger signs: the existing catalogue (`symptoms/catalogue.py`): WHO, *Pregnancy, Childbirth, Postpartum and Newborn
  Care* (PCPNC), 3rd ed., 2015, C15 "Advise on danger signs" (antenatal), section D (postpartum), sections J–K and the
  WHO 2022 postnatal recommendations (newborn). The field advice is **our wording** of C15's two instructions (WHO text
  is CC BY-NC-SA 3.0 IGO, design X15).
- Screening levels: `momcare_model/safety_net.py` platform table (WHO 2024 Hb Table 3, ACOG 222 BP lines, MEOWS after
  Singh 2012, ADA glucose), imported, never retyped. Plausibility: `VITAL_LIMITS`.
- No new clinical number was introduced. Not reviewed by an obstetrician: the severity mapping, the suggested
  referral, the far-from-home distance and every threshold reused here.

## Fault injections (each protection removed, its test seen to fail, then restored)

23 protections, each removed in turn by a script (`git checkout` restored each; the tree was clean after), its test
run and seen to **fail**:

| # | Protection removed | Test that failed |
|---|---|---|
| 1 | field worker kept out of `NGO_ROLE_CODES` (added it) | `test_a_field_worker_reaches_no_ngo_portal_endpoint` |
| 2 | registration needs her `community_outreach` consent | `test_a_woman_is_registered_only_with_her_consent` |
| 3 | her home's coordinates need `home_location` | `test_her_home_location_is_kept_only_with_its_own_consent` |
| 4 | a replayed visit is found by its client id | `test_a_replayed_batch_creates_nothing` |
| 5 | a referral needs her per-referral acknowledgement | `test_no_referral_is_sent_without_her_acknowledgement_for_it` |
| 6 | the NGO payload is built field by field (added the link's `patient_id`) | `test_the_ngo_payload_carries_no_hospital_data_even_after_enrolment` |
| 7 | a hospital with `community_referrals` off is refused | `test_a_hospital_that_switched_referrals_off_is_neither_offered_nor_reachable` |
| 8 | the hospital's reason must be a category | `test_the_hospital_answers_only_with_a_category` |
| 9 | withdrawal clears the visits' notes and check-in | `test_withdrawing_consent_de_identifies_her_and_keeps_the_counts` |
| 10 | a survey response stores no respondent (stored her record id instead) | `test_she_answers_in_her_app_once_and_anonymously` |
| 11 | small survey counts shown as "<5" | `test_results_suppress_small_counts_and_free_text_is_for_the_admin_only` |
| 12 | free text for the NGO admin only | same test |
| 13 | a field worker works only their own women | `test_a_field_worker_works_their_own_women_and_another_ngo_is_a_404` |
| 14 | the portal scopes to the caller's NGO | same test (another NGO's woman 404) |
| 15 | the hospital inbox scopes to the caller's hospital | `test_another_hospital_and_another_ngo_get_404` |
| 16 | branch reach in the hospital inbox | `test_a_referral_to_a_branch_tells_that_branchs_care_managers` |
| 17 | onboarding and `mark_enrolled` in one transaction | `test_a_referral_decided_while_the_form_was_saved_undoes_the_onboarding` (a patient was left behind) |
| 18 | an expired link code does not link | `test_an_expired_code_does_not_link` |
| 19 | a stale member edit is a conflict | `test_a_stale_edit_is_a_conflict_with_the_server_copy` |
| 20 | the urgency is raised to the worst danger sign | `test_a_referral_from_a_home_visit_reaches_the_hospitals_inbox` |
| 21 | the one-open-referral constraint answers 409 | `test_one_open_referral_per_woman_per_hospital_and_the_ngo_may_cancel` |
| 22 | RLS: the link is hospital-only (policy widened to "whoever sees the referral", migration edited, `--create-db`) | `test_rls_a_referral_is_visible_to_exactly_its_ngo_and_its_hospital` (`[1, 1, 0, 0] != [1, 0, 0, 0]`: the NGO read the link) |
| 23 | the home-visit and screening triggers (dropped from the migration, `--create-db`) | `test_visits_are_immutable_and_a_correction_names_the_visit_it_corrects` |

## Verification (4 Dec 2026, on the final code)

- `uv run pytest -q -p no:cacheprovider --create-db`: **3523 passed, 5 skipped** (Phase 20 ended at 3475; 47 new
  Phase 21 tests in `community/tests/` -- field 27, referrals 14, surveys 6 -- and the feature-gate parameter for
  `community_referrals`). Two existing guards were extended on purpose: the NGO policy list
  (`emergencies/tests/test_rls_and_concurrency.py`) and the feature-gate coverage list; the dashboard KPI shape test
  gains `community_referrals_pending`; the seed test gains the field-worker login and the Phase 21 ids' idempotency.
- `uv run ruff check .`: all checks passed; `uv run ruff format` on every changed Python file (the generated
  migrations included).
- `uv run mypy momcare_platform`: no issues in 1095 source files.
- `uv run lint-imports`: 2 contracts kept, 0 broken (it caught the seed importing the community module directly; it
  now goes through importlib and the app registry).
- `uv run python manage.py makemigrations --check --dry-run`: no changes detected.
- `uv run python manage.py spectacular --validate --fail-on-warn`: exit 0, zero warnings.
- `uv run python scripts/verify_rls.py --fresh`: **all 155 checks passed** (Phase 20: 136) -- every community and
  survey table its NGO's only, the referral exactly its two tenants, the events following it, the link hospital-only,
  "an NGO session reads zero rows of all 77 hospital tables" (now including the link), the seven new trigger checks,
  and the one-time de-identification allowed.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (the server as a NOBYPASSRLS role, like production),
  run twice (the second after the seed's import fix): **661 ok, 29 4xx (the documented set, none new), ERR only the
  three AI-without-key 503s, no traceback in the server log**. Every one of the 45 new requests answers 2xx against the
  running server: web `NGO — Field Workers` (2), `NGO — Community Members` (5), `NGO — Home Visits` (2), `NGO — Visit
  Checklists` (6), `NGO — Referrals` (5), `NGO — Feedback` (7), `Community Referrals` (5, Enrol Referred Woman 201);
  mobile `NGO Field — Sync` (4: the fixed-id batch, its replay, changes), `NGO Field — Members` (1), `NGO Field —
  Referrals` (3), `My Community` (3), `My Surveys` (2).
- Not verified: a real field app (none exists yet), real GPS accuracy, real gzip clients beyond the test's own body,
  Urdu wording by a native reviewer, any threshold by an obstetrician.
