# API check: run the Postman collections for real

The two collections in `docs/api/` are the frontend's contract. These scripts run them, so a
request whose example body the server refuses, or one pointing at an id nobody sets, is found here
instead of by the frontend engineer.

| Script | What it does |
|---|---|
| `full_local.sh` | Fresh local database → `migrate` → `runserver` → seed (`manage.py seed_api_check`) → every request in both collections, each folder as the right role. Creates and changes data, so **local only**. |
| `run.py --mode read-only` | GET requests only, against any server including the live API, signed in as one account whose password is read from an environment variable (never typed on the command line). |
| `chain_ids.py` | Adds test scripts to the collections that save the id a Create (or the first row of a List) returns into the matching variable. Re-run it after adding requests. |

```bash
npm i -g newman                      # once
scripts/api_check/full_local.sh --show-errors

API_CHECK_PASSWORD=... uv run python scripts/api_check/run.py --mode read-only \
    --base-url https://api.momcare.solutions --email test-admin@example.com --role hospital_admin \
    --var pregnancy_id=<uuid> --var patient_id=<uuid>
```

## Reading the result

`ok` is a 2xx, `ERR` a 5xx or no response (the run exits non-zero), `4xx` is printed for a human to
judge. On a fresh database (2 Dec 2026, Phase 15: 470 ok across both collections, run as the NOBYPASSRLS role) the 4xx that remain are correct answers, not bugs:

- **Business rules the folder order runs into on purpose:** Delete Location/Staff before they are
  deactivated, Open New Pregnancy while one is active, Escalate/Bulk Review of an already-reviewed
  assessment, Activate/Deactivate the active summary template.
- **Records the seed does not create:** join requests (Get/Reject Request, Onboard From Join
  Request, Withdraw My Request), hospital care-plan preferences, notifications, an AI summary.
- **Deleted earlier in the same run:** the clinical tag and secondary provider that later requests
  refer to.
- **AI calls without an OpenRouter key locally:** Enhance Note Wording, Create/Review Summary
  Template answer 503; Update AI Config answers 400 (the model list cannot be fetched).
- **Sessions (Phase 4):** Revoke All Sessions answers 401 in both collections — the run signs in once
  per role, and Revoke Session just before it ended that only session.
- **Devices (Phase 5):** Assign Device to Pregnancy answers 400: the seed's band (`API-BAND-0001`) is already on
  her pregnancy, and a pregnancy has one band. Unassign Device then frees it, so the mobile My Device folder can
  pair it again.
- **Documents (Phase 6):** Reject Lab Review answers 409: it runs after Verify Lab Review on the same review,
  and a decided review cannot be decided again. Multipart requests upload
  `scripts/api_check/fixtures/sample_document.png` (a synthetic lab report; newman resolves the path from the
  repository root, so run from there; in Postman pick any file). The seed records her document-storage consent.
  Locally the OCR engine is the fake one (`engine: "fake"` in the responses).
- **Example data tied to a generated plan:** Create Care Plan Adjustment names a food (`oats`) that
  the generated plan may not contain.
- **Notifications (Phase 7):** Organization → Mark Notification Read (the pre-Phase-7 alias) answers 404: the feed is
  per person since Phase 7 and the hospital admin has none at that point (the seed's High alert tells the provider),
  so List Notifications saved no id. The Notifications folder runs later, after other folders have produced rows.
  The seed adds an emergency contact with her `family_alerts` consent before its High reading, so the family email is
  written (in memory, never sent) and `presence_token` lets the Public folder use the "I am with her" link once.
- **Clinical workflows (Phase 8):** every new request answers 2xx on a fresh database. The seed adds a
  scheduled care-plan medicine (`scheduled_medication_id`), a symptom report, an instruction, three free
  slots (`bookable_slot_id`, `reschedule_slot_id`, `staff_reschedule_slot_id`), a booked appointment that has
  already started (`past_appointment_id`, for Mark No-Show) and the time for Create Slot (`new_slot_starts_at`).
  Stop Medication Schedule runs before Set Medication Schedule, which re-activates it for the app's doses.
- **Platform console (Phase 9):** every request in the ten `Platform Admin — …` folders runs as the platform admin
  and answers 2xx on a fresh database. The seed adds two pending hospitals (`pending_hospital_id`: approved, then
  suspended and reactivated, with a licence scan on file; `reject_hospital_id`: rejected), two approved hospitals
  with a pending deactivation request each (`deactivation_request_id` approved, `dismiss_deactivation_request_id`
  dismissed) and a nurse account for the Users folder (`governed_user_id`), never one of the run's own logins. The
  two-factor requests are in the web Auth folder, which the runner skips (they change the account's sign-in).
- **NGO portal (Phase 10A):** every request in `NGO Applications`, `Platform Admin — NGO Applications`, the six
  `NGO — …` folders (as the seed's `ngo_admin`), the hospital's `Band Applications` and the mobile `Bands` folder
  answers 2xx on a fresh database. The seed adds a verified NGO covering Punjab (`band_ngo_id`, logins
  `ngo-admin@apicheck.test` and `ngo-coordinator@apicheck.test`), five of its bands (one lent to the API Check
  Hospital and silent for a day, so `ngo_task_id` exists), two pending band applications from women not enrolled
  anywhere (`band_application_id` approved and allocated, `band_reject_application_id` rejected), a patient with no
  app account for the hospital's own application (`band_patient_id`), and two NGO applications for the console
  (`ngo_review_id` pending with an optional document to reject; `ngo_reject_id` already under review). Update My
  Profile's 400 ("phone already registered") predates this phase: the web onboarding example uses the same number.
- **NGO emergencies and outreach (Phase 10B):** every request in the eight new `NGO — …` folders (as the seed's
  `ngo_admin`), the hospital's `Emergencies` folder and the mobile `Emergency` and `Health Camps` folders answers 2xx
  on a fresh database. The seed adds an ambulance of the seed NGO (`ngo_ambulance_id`), four SOS cases from women
  enrolled nowhere in Punjab (`emergency_case_id` waiting, run to close by the NGO folder; `emergency_decline_case_id`
  to decline; `emergency_cancel_case_id` already accepted, to cancel; `hospital_handover_case_id` already handed over
  at the API Check Hospital, closed by the hospital folder), a camp that has started (`held_camp_id`), an upcoming
  camp near the mobile folder's location, a programme to close (`closable_programme_id`), and the ids for the
  band-loan coordination notes (`ngo_band_loan_id`, `hospital_loaned_band_id`). The hospital `Emergencies` and the
  mobile `Emergency` / `Health Camps` folders sit before the Sessions folders, which sign their accounts out.
- **Patient transfer (Phase 11):** every request in the web `Patient Transfers` folder and the mobile Get My
  Hospital answers 2xx on a fresh database. The seed adds a second approved hospital (`receiving_hospital_id`, its
  branch `receiving_location_id`, login `referral-admin@apicheck.test` as the run's `receiving_admin` — List
  Incoming, Decline and Accept run as it) and three women of the API Check Hospital kept for transfers (never the
  run's main mother): `transfer_patient_id` (requested by the folder, then accepted, moving her to the second
  hospital), and two already referred (`cancel_transfer_id` to withdraw, `decline_transfer_id` to decline). The
  folder sits before the Sessions folder.

- **Reports (Phase 12):** every request in the web `Reports` folder answers 2xx on a fresh database (no seed
  change: the seed's hospital, its patients and provider are enough). Create Export runs inline (no broker), so
  Get Export already carries a download link; Get Population Insight runs as the provider (an administrator has
  no care team and gets 403).

- **Scale and operations (Phase 13):** every request in the web `Account Closures` and `Platform Admin — Account
  Closures` folders and the mobile `My Data` folder answers 2xx on a fresh database. The seed adds four pending
  closure requests from app accounts kept for it (never the run's main mother): two of the API Check Hospital
  (`account_closure_id` completed, `reject_account_closure_id` rejected) and two enrolled nowhere, for the console
  (`console_account_closure_id`, `console_reject_account_closure_id`). The mother's own Request Account Closure stays
  pending (nobody decides it in the run), so her later requests keep working. Her data export runs inline (no
  broker), so Get My Data Export already carries a download link. Every request also works under `/api/v1/`.

- **Nutrition daily log (Phase 14):** every request in the web `Nutrition Logs` folder, the mobile `My Nutrition`
  folder and both `Meta` → Get Nutrition Requirements answers 2xx on a fresh database. No FatSecret key locally, so
  Search Foods answers from the local USDA SR28 table (`provider: "local"`, `fallback_reason: "no_api_key"`); the meal
  photo engine is `none` (no guess). Upload Meal Photo sends the same synthetic PNG as the document folders and Confirm
  Meal Photo keeps it (the seed records her document-storage consent). The seed adds one more meal photo still waiting
  for her answer (`discard_meal_photo_id`) for Discard Meal Photo. Delete My Food Entry runs last in the folder.

- **Real band integration (Phase 15):** every request in the new web `Device Calibration` folder (as the provider),
  the four new `Platform Admin — Device Models` requests and the mobile `My Device` requests with their new version
  fields answers 2xx on a fresh database. The seed adds a catalogue model (`calibration_model_id`, "API Check
  Wearables Pulse Band (simulated)") and a second band of the API Check Hospital (`calibration_device_id`,
  `API-BAND-CAL-01`, firmware 2.4.1) on a woman kept for it (Rabia Calibration, never the run's main mother), paired,
  with one stored window carrying a blood pressure; `calibration_measured_at` falls inside it, so Create Calibration
  Check is matched. Create Device Model Validation sends a **placeholder** citation (a published-study validation)
  and Revoke Device Model Validation takes it back, so the run leaves no model validated. Create/Update Device Model
  no longer send `clinically_validated` (400 since Phase 15). Simulated data only: nothing here is a real band.
- **The clinician's day (Phase 17):** every new request -- web `Pregnancy Visits → Get ANC Schedule`, `Clinical
  Reminders` (as the provider), `Tasks` and `Handovers` (as the nurse), `Reports → Get Alert Response Times`,
  `Patients → List Patients by Care Activity`; mobile `My Visits → Get My ANC Schedule` -- answers 2xx on a fresh
  database. The seed puts its care team on the main branch (tasks and handovers are reached by branch), adds a
  mother at 28+3 weeks first seen nine weeks ago (`anc_patient_id`: WHO contact 3 overdue, GDM screen due), an open
  task to cancel (`cancel_task_id`), a submitted handover from the provider to the nurse (`ack_handover_id`) and a
  due time two days ahead (`task_due_at`; a task's due time cannot be in the past).
- **Birth, postnatal care and mental health (Phase 18):** every new request -- web `Delivery & Postnatal` and `Mental
  Health Screening` (as the provider), `Printouts` (as the nurse: the administrator's session is signed out by the
  earlier Sessions folder), the new `Meta` requests; mobile `My Birth Record` (as the seed's postnatal mother,
  `postnatal@apicheck.test`), `My Screening`, `My Printouts` and `Meta` -- answers 2xx on a fresh database. The seed
  adds Saima Postnatal (birth 72 h ago, a live-born baby `newborn_id`, a calm EPDS and one with an item-10 answer that
  raised the High `mental_health` alert: `screening_id`), Nadia Discharge (birth 40 days ago, no live alert:
  `discharge_pregnancy_id`), `pnc_delivered_at` (Record Birth re-sends it: a correction, 200) and `pnc_visited_at`.
  The mobile `My Data` and `My Sessions` folders stay last.

- **Content, announcements and support (Phase 20):** every new request -- web `Platform Admin — Content` (21, as the
  platform admin: an email wording drafted, edited, previewed, submitted, approved, published and retired; a new tip
  drafted and rejected; a consent text published with a timestamped version id; a **placeholder** helpline and a
  danger-sign wording left as drafts; a weekly recording uploaded from `fixtures/sample_audio.mp3`, a synthetic MP3
  with no sound), `Support` (as the nurse), `NGO — Support` (as the NGO admin), `Announcements` (as the nurse),
  `Platform Admin — Announcements`, `Platform Admin — Support` and the two new `Meta` reads; mobile `Announcements`,
  `Weekly Content` and `Meta` -- answers 2xx on a fresh database. The seed adds three of the nurse's support requests
  (`support_ticket_id` worked by the console, `closable_ticket_id` she closes, `redact_ticket_id` /
  `redact_message_id` redacted), a published announcement for the hospital, NGO and app portals (`announcement_id`)
  and `platform_admin_id`. **No crisis helpline is seeded**, even here: Get Crisis Helplines answers `helplines: null`.

- **NGO field work (Phase 21):** every new request -- web `NGO — Field Workers`, `NGO — Community Members`, `NGO —
  Home Visits`, `NGO — Visit Checklists`, `NGO — Referrals`, `NGO — Feedback` (as the NGO admin) and `Community
  Referrals` (as the care manager, who works referrals: acknowledge, outcome, and Enrol Referred Woman through the
  onboarding form); mobile `NGO Field — Sync`, `NGO Field — Members`, `NGO Field — Referrals` (as the seed's field
  worker, `field-worker@apicheck.test`), `My Community` and `My Surveys` (as the mother) -- answers 2xx on a fresh
  database. The seed adds the field worker, a published checklist (`ngo_checklist_id`), six women in the NGO's
  register through the field app's own service (`community_member_id` with her home and a home visit
  `home_visit_id`; `community_member_2_id` whose consent the portal withdraws; `community_member_3_id` the portal
  refers), three referrals to the API Check Hospital (`community_referral_id` = `ngo_referral_id`, acknowledged and
  contacted by the hospital; `community_referral_enrol_id`, enrolled by Enrol Referred Woman;
  `ngo_referral_cancel_id`, cancelled by the NGO) and an open survey with four anonymous answers (`survey_id`). Sync
  Field Batch sends fixed client ids, so Replay Field Batch answers every item `duplicate`. Get Link Code saves the
  code that Link My NGO Record uses; the mother then answers the survey. These mobile folders sit before `My Data` /
  `My Sessions`, which stay last.

- **NGO operations (Phase 22):** every new request -- web `Locations` → Set Location Coordinates (hospital admin),
  `NGO — Health Camps` (Record Camp Screenings, List Camp Screenings, Get Camp Screening Summary on the seed's held
  camp), `NGO — Emergencies` (Relay Ambulance Positions and Get Emergency Track right after Dispatch Ambulance, while
  the case is live; Open Emergency From Referral on the seed's `emergency_referral_id`), `NGO — Supplies`, `NGO — Rota`,
  `NGO — Training`, `NGO — Impact Report` (as the NGO admin); mobile `NGO Field — Ambulance` and Sync Camp Screening and
  Distribution in `NGO Field — Sync` (as the field worker) -- answers 2xx on a fresh database. The seed adds a second
  ambulance `API-AMB-02` whose driver is the field worker (`seed_crew_member_id`, `crew_ambulance_id`), already
  dispatched on an SOS case (`crew_case_id`) so the crew app's positions are accepted, a supply item with 500 tablets
  received (`supply_item_id`) for the field distribution, and an open emergency community referral to the API Check
  Hospital (`emergency_referral_id`). Times in the bodies are `{{$isoTimestamp}}` (fixes and camp screenings must be
  recent), and the crew's fix takes a fresh `{{$guid}}`. The rota uses fixed January 2027 shifts.
- **Admin panel (Phase 23):** every new request -- web `Platform Admin — Plans & Billing`, `… — AI Usage`,
  `… — Security`, `… — Compliance` (as the platform admin), `Bulk Onboarding` (as the hospital admin, before
  `Sessions`), the four billing requests in `Organization` and the two compliance exports in `Reports` -- answers 2xx
  on a fresh database. The seed adds a plan (`plan_id`, code `api-check-standard`), the API Check Hospital's active
  subscription with last month's invoice already issued (`invoice_id`) and an older draft (`void_invoice_id`), a second
  approved hospital on a trial (`billing_hospital_id`: Set Hospital Subscription makes it active so the folder can
  draft, issue and mark paid last month's invoice, `invoice_month`), three AI usage rows, and two staff imports of the
  hospital (`import_job_id` with one bad row, `runnable_import_job_id` clean). Upload Import sends
  `scripts/api_check/fixtures/staff_import.csv` (one bad row: answers 202 `invalid`). The IP-rule requests create an
  **inactive** rule, so a run never locks the console out; Update Retention Setting is followed by its reset.

## Run it as production does

`RESTRICTED=1 scripts/api_check/full_local.sh` connects the server as a NOBYPASSRLS role
(`momcare_app_local`, created and granted by the script), the way production's `momcare_app` runs.
Ordinary local runs and CI use one BYPASSRLS role, so they cannot see a request that only works
because row-level security is not applied. On 2 Dec 2026 this mode found two such 500s already in
production (hospital sign-in, Invite Staff) — both fixed. **Run it at the end of every phase.**
