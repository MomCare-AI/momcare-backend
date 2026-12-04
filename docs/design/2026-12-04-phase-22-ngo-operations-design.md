# Phase 22: NGO operations -- camp screening, supplies, live ambulance GPS and ETA, crew rota and training, impact report

**Date:** 2026-12-04 · **Status:** In review · **Branch:** `feat/phase-22-ngo-operations` (stacked on
`feat/phase-21-ngo-field`)
**Master design:** `2026-12-03-phases-16-23-design.md` §0–§4 (X7 offline sync, X8 PDF, X9 derived on read, X12 provider
interfaces with honest defaults, X13 the tenancy checklist, 4.1 the new tables' tenancy), §5 (N5 camp screening, N3
supplies, N4 live ambulance GPS + ETA, N7 crew rota and training, N6 donor/impact report), §6 "Phase 22", §7, §8, §9.
Roadmap tracker row 22. Plan: this document.

## Goal

Give an NGO the operational tools around the field work of Phase 21: record what its teams measure at health camps
(and send a woman on when a value is out of range), keep its supplies beyond bands, see its ambulance live on an
emergency with an honest ETA, keep a crew rota and the crew's certificates, and report its work to a funder without
identifying anyone. All five items were built; the cut line (training records and the donor PDF) was not needed.

The hard data rule still holds everywhere: **an NGO session reads zero rows of every hospital table** (77, checked),
nothing an NGO measures becomes a hospital reading or raises a hospital alert, and the new location data (ambulance
fixes) is shared only while her own location is.

## What was built

### 1. Camp screening (N5) -- `community/camps.py`
- **The Phase 21 `ScreeningResult`, not a new table**: a `camp` context and the `camp` it was taken at. **Identity
  follows consent**: an item names a woman of the register who holds her `community_outreach` consent (`member`), or is
  an anonymous **walk-in** (`walk_in: true`, `member` NULL) whose values only count. Only a camp screening may be
  anonymous (CHECK), and a camp screening always names its camp (CHECK).
- Levels from `momcare_model.safety_net.evaluate()` with the **platform rules only** (the Phase 21 function, unchanged).
  A Medium result suggests "Refer to a health facility", High "Refer today" (urgent) -- for a named woman the answer
  carries a **`referral_prefill`** (member, screening, urgency, note) that a person sends through the existing `POST
  /api/ngo/referrals/` (with `screening`); nothing is ever sent automatically. A walk-in gets advice instead: a referral
  carries her identity to a hospital, so it needs her in the register with her consent.
- The referral now records the screening it was sent on (`CommunityReferral.screening`, never shown to the hospital),
  so a camp can say how many it referred and how many ended enrolled.
- Entry: the portal's batch `POST /api/ngo/camps/{id}/screenings/` (admin, coordinator) **runs the field sync's own
  handler**, and the field app sends the same records as `camp_screening` sync items -- one rule set for both. A field
  worker names only her own women (the Phase 21 rule). `measured_at` must fall during the camp (± 2 h); a cancelled
  camp refuses. A correction (`corrects`, same woman, same camp) replaces the row it names in every count.
- Reading: `GET /api/ngo/camps/{id}/screenings/` (values, level, who was screened or "walk-in", who measured, the
  referral sent on it) and `.../summary/` (screened, women of the register, walk-ins, out of range, refer today,
  referred, enrolled -- 1-4 shown as "<5"). The NGO report's `camps` section gains the same figures for the period.
- **Never a `VitalReading`, never an alert** (tested). Her app (`/api/my-community/`, her linked record) shows what was
  measured at camps; her data export follows.

### 2. Supplies (N3) -- `modules/pregnancy/supplies` (label `supplies`)
- **`SupplyItem`** (name, category: IFA tablets / calcium / ORS / clean delivery kit / test strips / other, unit,
  reorder level, retire with a reason) and the append-only **`StockMovement`** ledger (receive, distribute to a woman,
  to_camp, expire, adjust; signed `change` whose sign follows the kind -- CHECK; batch and expiry, the camp, the woman,
  the home visit, a note; the field app's `client_id`). A database trigger refuses UPDATE and DELETE even through the
  bypass: a mistake is an `adjust` that says why.
- **Stock on hand is the ledger's sum**, computed in the database on read (one subquery per list), never a stored
  count. Low stock = on hand ≤ reorder level, derived on read (`/api/ngo/supplies/low-stock/`).
- Every movement locks the item's row first. The portal refuses to go below zero (409 `insufficient_stock` with
  `on_hand`); the field app's offline `distribution` items are **kept even then** -- they already happened -- and show
  as a negative balance for a coordinator to reconcile.
- A distribution names a woman only with her `community_outreach` consent. **A programme record, never a
  prescription**: nothing reaches a hospital table or a care plan. Her app shows what the NGO handed her.
- Endpoints: `GET|POST /api/ngo/supplies/`, `GET|PATCH …/{id}/`, `POST …/{id}/retire/`, `GET|POST …/{id}/movements/`,
  `GET /api/ngo/supplies/low-stock/`; field sync item `distribution`.

### 3. NgoTask: the last two subjects (§1.2 gap 4, finished)
`NgoTask` names exactly one of four subjects (CHECK): a band, a woman of the register, **a supply item, a training
record**. The `generate_ngo_tasks` sweep now opens one `low_stock` task per low item and one `certification_expiring`
task per certificate expiring within 30 days (or expired), tells the NGO's admins and coordinators (in-app types
`low_stock`, `certification_expiring`, both mutable), and **closes them once the cause is gone** (restocked above the
reorder level; renewed). The task payload gains `subject` = `supply_item` | `training_record` and their briefs.

### 4. Live ambulance positions and the ETA (N4) -- `emergencies/tracking.py`, `routing.py`
- **`CrewMember.user`**: a crew member may be linked to an account of the same NGO (a field worker); one account is
  one active crew member.
- **`AmbulancePosition`** (lat, lng, accuracy, speed, heading, `recorded_at`, source crew app | portal). Accepted
  **only while the ambulance is committed to a case** (dispatched, en route, arrived) -- the server finds the case, the
  app never names it -- **and only while the NGO's access grant on it is live**: 409 `no_live_case` / `access_ended`
  for the batch; a fix timed before the dispatch is rejected. Idempotent on (ambulance, `recorded_at`); the batch
  follows X7 (≤ 100, 1 MB, gzip, a `client_id` per item, each in its own savepoint).
- **Who reads a fix (RLS):** the owning NGO **through its live grant**, the case's hospital **while the vehicle is
  committed**; after the case no tenant session reads one, so the last fixes near her home are never a back door to her
  location. UPDATE always refused; DELETE only through the bypass (the retention sweep).
- Crew app (`IsNgoFieldStaff`, under `/api/ngo/field/` so a field worker still reaches nothing else of the NGO's):
  `GET /api/ngo/field/ambulance/` (its ambulance and the case it is on -- her location and callback through the grant,
  as the portal shows them) and `POST …/positions/`. Portal: `POST /api/ngo/ambulances/{id}/positions/` (a coordinator
  relays), `GET /api/ngo/emergencies/{id}/track/` (the owner's newest 500 fixes, the latest and the ETA; empty once the
  grant ends).
- **The ETA is derived on read** from the newest fix (`tracking.eta_for`): to her while she is being reached
  (dispatched, en route; her contact point read through each caller's own access), to the destination branch once she
  is on board (arrived; `Location.latitude/longitude`, else `destination_not_located`). **`routing.py`** is a provider
  interface: `straight_line` (default) = haversine × 1.4 at 30 km/h, **`estimate: true`**, with its basis said in
  words; `osrm` when `MOMCARE_ROUTING_OSRM_URL` points at a self-hosted server (`estimate: false`, "no live traffic"),
  falling back to the straight line with `fallback_reason: provider_unavailable`. Every ETA names its `provider`, says
  `estimate`, and gives the last fix's age and `stale`. The newest fix refreshes `EmergencyCase.eta_at` while she is
  being reached (`eta_provider` says it was computed; "" = a person set it).
- Who sees what: **her app** the ETA only (time, distance, provider, fix age -- never a coordinate, never the track);
  **the hospital** the ETA and the latest fix; **the owning NGO** the track.
- **`Location.latitude/longitude`** (§1.2 gap 5): `PUT /api/locations/{id}/coordinates/` (hospital admin; read-only on
  the location payload).
- Retention: `prune_ambulance_positions` (command + daily beat) deletes a finished case's fixes after 30 days, keeping
  its first and last point.
- **NGO-raised emergency** (design N1/N4): `POST /api/ngo/referrals/{id}/emergency/` opens a case from one of the NGO's
  own open **emergency** referrals, **owned at once** (`source: ngo_field`, accepted, its grant created; never routed to
  another NGO). The case goes to the referral's hospital; her location is the point given, else her registered home
  with her `home_location` consent; basis `ngo_recorded` (her acknowledgement with the referral). If she linked her app
  to the NGO's record, her app sees the case (and its ETA). One open case per referral.

### 5. Crew rota and training records (N7) -- `emergencies/rota.py`
- **`CrewShift`** (crew member, ambulance or on call, role, start, end ≤ 24 h, note; cancelled, never deleted). **Two
  live shifts of one person never overlap**: every write locks the crew member's row and then checks (no `btree_gist`);
  two coordinators booking one driver at once -- exactly one wins (tested with two connections). "On duty now" is
  derived; the ambulance's own status is never changed by the rota. `GET /api/ngo/rota/?date=` gives the day by
  ambulance, who is on duty now and which ambulances nobody covers.
- **`TrainingRecord`** (a crew member **or** an NGO account -- CHECK; course, provider, certificate number, completed,
  expires). Status valid / expiring (30 days) / expired / no expiry, derived. **Verified by someone other than its
  holder**; changing what was certified clears the verification; withdrawn with a reason (its task cancelled). No
  certificate files (no NGO file store yet).
- Endpoints: `GET|POST /api/ngo/crew-shifts/`, `GET|PATCH …/{id}/`, `POST …/{id}/cancel/`, `GET /api/ngo/rota/`,
  `GET|POST /api/ngo/training-records/`, `GET|PATCH …/{id}/`, `POST …/{id}/verify|withdraw/`, `GET …/expiring/?days=`.

### 6. Donor and impact report (N6) -- `outreach/impact.py`
- `GET /api/ngo/reports/impact/?from=&to=&programme=` and `…/export/?format=pdf|csv` (synchronous; PDF through
  `core/common/pdf.py`, English). Sections: reach (women reached; walk-ins screened; newly registered), home visits,
  screenings (out-of-range share), referrals (and how many ended enrolled), camps, programmes, bands, emergencies
  (response times over ≥ 5 cases), supplies handed out (quantities), survey ratings (means over ≥ 5 answers).
- **De-identified by construction**: every count of people -- or of visits, screenings, referrals and cases about
  them -- of 1-4 is "<5"; **a percentage only when both its parts are 0 or ≥ 5** (so "2 of 40" cannot be read back from
  "5 %"); no name, phone or record id (a test walks every key); **never survey free text**.
- **SDG 3.1 as context, not a claim**: the target, how the process indicators relate, and indicators 3.1.1 (MMR) and
  3.1.2 (skilled birth attendance) listed `not_computable` with the reason (no deaths or denominators; the NGO never
  sees birth outcomes).
- With `programme`, only attributable sections narrow (its camps and their screenings and referrals, its beneficiaries
  and their bands, its surveys, supplies taken to its camps); each section says its `scope` (`ngo` | `programme`).
- A fixed number of aggregate queries (tested).

### 7. Everything else the phase had to touch (design §8)
- Notification types `low_stock`, `certification_expiring` (mutable in the NGO's settings).
- Her NGO record (`/api/my-community/`, and so her data export) gains `camp_screenings` and `supplies_received`.
- Transfer: no new table carries an `organization` column (all NGO tenant); the coverage test is unaffected.
- `scripts/verify_rls.py`, `seed_api_check`, both Postman collections, the API-check runner's role map, CLAUDE.md,
  DEPLOY.md, the roadmap row.
- **A fix outside the phase's own code**: the NGO's existing report (`/api/ngo/reports/`) answered **500** for a date
  of the right shape but impossible (`2026-13-01`: `parse_date` raises instead of returning None); it, the new report,
  the rota and the ledger filters now answer 400.

## Data model and tenancy

```
SupplyItem, StockMovement (append-only)                          → ngo  (app.current_ngo_id)
CrewShift, TrainingRecord                                         → ngo
AmbulancePosition (UPDATE refused, DELETE bypass only)           → ngo AND a live EmergencyAccessGrant of its case,
                                                                    OR the case's organization while dispatched /
                                                                    en_route / arrived
ScreeningResult (Phase 21 table)                                  → ngo ; + context camp, camp, member NULL = walk-in
CommunityReferral (Phase 21)                                      → + screening (never in the hospital payload)
NgoTask                                                           → ngo ; exactly one of device, community_member,
                                                                    supply_item, training_record
CrewMember.user, EmergencyCase.eta_provider / community_referral  → existing policies
Location.latitude / longitude                                     → existing policy (organization)
```

RLS fail-closed in the creating migrations (`supplies.0002`, `emergencies.0004`), settings read through scalar
subqueries (Phase 13).

## Endpoints

| Who | Endpoint |
|---|---|
| NGO portal (`IsNgoMember`) | `GET|POST /api/ngo/camps/{id}/screenings/`, `GET …/screenings/summary/`; `GET|POST /api/ngo/supplies/`, `GET /api/ngo/supplies/low-stock/`, `GET|PATCH …/{id}/`, `POST …/{id}/retire/`, `GET|POST …/{id}/movements/`; `POST /api/ngo/ambulances/{id}/positions/`, `GET /api/ngo/emergencies/{id}/track/`, `POST /api/ngo/referrals/{id}/emergency/`; `GET|POST /api/ngo/crew-shifts/`, `GET|PATCH …/{id}/`, `POST …/{id}/cancel/`, `GET /api/ngo/rota/`; `GET|POST /api/ngo/training-records/`, `GET …/expiring/`, `GET|PATCH …/{id}/`, `POST …/{id}/verify|withdraw/`; `GET /api/ngo/reports/impact/`, `GET …/impact/export/?format=pdf|csv`; crew `user` on `/api/ngo/crew/` |
| Field app (`IsNgoFieldStaff`) | `GET /api/ngo/field/ambulance/`, `POST /api/ngo/field/ambulance/positions/`; sync items `camp_screening`, `distribution` |
| Hospital | `PUT /api/locations/{id}/coordinates/` (hospital admin); `GET /api/emergencies/{id}/` gains `eta` (+ latest fix) |
| Her app | `GET /api/my-emergency/` gains `eta` (no coordinates); `GET /api/my-community/` gains `camp_screenings`, `supplies_received` |

## Builder's calls

1. **Camp screening reuses `ScreeningResult`** (a `camp` context) rather than a second table: one levelling function,
   one immutability trigger, one place the referral reads from.
2. **A walk-in is a row with no identity** (`member` NULL, only at a camp -- CHECK), counted and never referable: a
   referral carries her identity to a hospital, which needs her in the register with her consent. The answer tells the
   worker to advise her and, with her consent, register her first.
3. **The measurement window is the camp ± 2 hours**: set-up before the advertised start and a queue that runs over; a
   time far outside it is the wrong camp or a wrong clock, refused rather than miscounted.
4. **The prefill keeps the Phase 21 mapping** (High → urgent "Refer today", Medium → routine "Refer"); the design's
   "urgent/emergency" for High stays with danger signs, which already raise a referral to emergency. Not reviewed by an
   obstetrician.
5. **The portal's camp batch runs the field sync's handler** (one rule set for app and portal); a field worker names
   only her own women at a camp too (the Phase 21 rule, fault-injected then).
6. **`CommunityReferral.screening`** is stored (to count referred / enrolled per camp) and never put in the hospital's
   payload (tested by value).
7. **One stock pool per item per NGO**; batch and expiry are recorded on movements, not tracked as separate stocks
   (deferred: per-batch stock, first-expiry-first-out, a field worker's own bag).
8. **A signed `change` column** whose sign follows the kind (CHECK); the API takes a positive `quantity` (signed only
   for `adjust`, which needs a note).
9. **`to_camp` is what the camp handed out**, one movement for the camp; leftovers come back as a positive `adjust`
   naming the camp. The impact report counts `distribute` + `to_camp` as handed out.
10. **The portal refuses negative stock; the field app does not.** A distribution synced from the field already
    happened in the world; refusing it would lose a true record. It is kept and the negative balance shows for a
    coordinator to reconcile (the receipt was not recorded).
11. **Low stock = on hand ≤ reorder level**, so a new item with nothing received reads "low" (out of stock) until the
    first receipt.
12. **The sweep closes its own tasks** once restocked / renewed (`done`, with the reason), so the task list does not
    fill with stale work; a coordinator can still close one earlier.
13. **The crew posts under `/api/ngo/field/ambulance/positions/`**, not `/api/ngo/ambulances/{id}/positions/` as the
    master design wrote: that path is the coordinator's relay (`IsNgoMember`), and keeping the crew under the field
    prefix keeps Phase 21's tested rule that a field worker reaches nothing else of the NGO's. The crew's account is
    resolved to its ambulance server-side; the app never names a vehicle or a case.
14. **Fixes are readable only while her location is shared** -- stricter than the master design's "→ ngo": the last
    fixes of a case sit at her door. After the case no tenant reads them; the retention keeps them for an incident
    review through the bypass, then prunes to first/last after 30 days (the design's figure).
15. **The batch is refused as a whole** without a live case or once the grant ended (409), and a fix timed before the
    dispatch (1 minute of clock tolerance) is refused per item: a fix belongs to exactly one case.
16. **Idempotency on (ambulance, `recorded_at`)** (the design), while the batch still requires the X7 `client_id` per
    item (uniform with every sync batch); the client id is not stored.
17. **The ETA counts from the fix, not from now** (`eta_at = recorded_at + duration`); `minutes` is from now (never
    below 0) and a fix older than 5 minutes is `stale`. An old fix therefore shows an honest "about now, last seen 7
    minutes ago" instead of a fresh-looking estimate.
18. **Two legs, one at a time**: to her until arrival, to the hospital after; no combined "her then the hospital" ETA.
19. **The destination branch**: her own branch when the destination is her hospital, else the destination hospital's
    first active branch with coordinates (by name), and the answer names it. A case has no branch field; adding one
    would change the Phase 10B destination contract.
20. **`eta_at` is refreshed silently** (no event per fix; the log keeps a person's ETA changes) and only on the to-her
    leg, where `eta_at` already meant "arrival at her"; `eta_provider` says it was computed.
21. **The hospital gets the latest fix, her app none** (the master design lists only time, distance, provider and fix
    age for both): the hospital is a clinical tenant preparing to receive her; her app needs only "how long".
22. **The straight-line numbers** (road factor 1.4, 30 km/h) are the design's, labelled builder's calls, configurable,
    and said in words in every answer; OSRM answers `estimate: false` with "no live traffic" in its basis. Answers are
    cached 2 minutes per fix and target (the apps poll).
23. **A crew account is any active account of the same NGO** (a field worker in practice), one active crew member per
    account (partial unique index).
24. **The crew app sees the case's location and callback** through the NGO's grant, like the portal: the crew are the
    responders the grant exists for.
25. **The NGO-raised case**: accepted and owned at once (the first-accept race has one runner), basis `ngo_recorded`
    (her referral acknowledgement -- design X5's per-case acknowledgement), location from the coordinator or her home
    with `home_location` consent, the hospital = the referral's, linked to her app only if she linked the record
    herself, one open case per referral. Field workers cannot open one (the portal's call).
26. **A shift is at most 24 hours**; an ended shift is part of the record (not editable); a shift is cancelled, never
    deleted.
27. **A training record's holder is a crew member XOR an NGO account**; the holder never verifies it; changing what
    was certified clears the verification; a course is recorded once completed (not in the future).
28. **Events about people are suppressed like people** in the impact report (a "3 visits" cell can single a woman
    out); supply quantities, camps and bands are not.
29. **A share only when both parts are 0 or ≥ 5**: "2 of 40" must not be recoverable from "5 %".
30. **The report's keys avoid "name"** (`ngo_name`, programme `title`, indicator `title`), so the identity-key test can
    forbid `name` everywhere.
31. **Programme scope per section** (`scope: ngo | programme`) rather than dropping unattributable sections: a funder
    sees what is and is not the programme's.
32. **`?format=pdf|csv`** (the design's parameter) is handled by the view, not DRF's renderer negotiation (which would
    otherwise answer 404 for an unknown format).
33. **Coordinates through their own endpoint** (hospital admin) and read-only on the location form: a location manager
    can edit the branch, not where every NGO routes ambulances.
34. **Postman folders**: web `NGO — Supplies`, `NGO — Rota`, `NGO — Training`, `NGO — Impact Report` (beside the other
    NGO folders), camp screening in the existing `NGO — Health Camps`, the relay and the track in `NGO — Emergencies`
    right after Dispatch Ambulance (the case is live then), `Locations` → Set Location Coordinates; mobile `NGO Field —
    Ambulance` and a new request in `NGO Field — Sync`.

## Deferred / not built in this phase

- **Crew status steps from the crew app** (en route, arrived, handed over): a coordinator still moves the case in the
  portal; the crew app posts fixes and reads the case.
- **Live-traffic routing, map tiles, a hosted OSRM**: only the provider interface and its configuration exist; no
  routing server was reachable from the build.
- **Per-batch stock, first-expiry-first-out, expiring-batch warnings, a field worker's own bag, stock transfers**
  between NGOs: one pool per item; batch and expiry are recorded on each movement.
- **Certificate files**: no NGO-owned file store exists (MediaAsset rows for NGOs are console-only).
- **Recurring shifts / rota templates, telling the crew of a shift** (no push channel for field workers).
- **A combined "pick up, then hospital" ETA** before the pickup.
- **Programme attribution of home visits, emergencies and the register** (no programme link on them): reported NGO-wide
  and labelled.
- **SDG 3.1.2 from hospital aggregates**: needs the owner's decision (§9.8); listed not computable.
- **Urdu PDFs** (X8) and an asynchronous export file for the impact report (the design's synchronous export was built).
- **Real-world measurement**: no crew app, GPS accuracy, battery cost of tracking or OSRM latency was measured.

## Sources and licences

- **Screening levels**: `momcare_model/safety_net.py` platform table (WHO 2024 Hb Table 3, ACOG 222 BP lines, MEOWS
  after Singh 2012, ADA glucose), imported, never retyped. Plausibility: `VITAL_LIMITS`. No new clinical number.
- **SDG 3.1**: United Nations, Sustainable Development Goal 3, target 3.1 and indicators 3.1.1 / 3.1.2 (global
  indicator framework, A/RES/71/313). A public target and indicator names, cited; no UN text beyond them.
- **OSRM** (BSD-2) on OpenStreetMap data (ODbL): self-hosted only; the public demo server's usage policy forbids
  production use, so no default URL.
- **Haversine** distance (`outreach.services.distance_km`, mean Earth radius 6371 km). The road factor 1.4 and 30 km/h
  are builder's calls (design N4), not measurements.
- Not reviewed by an obstetrician: the Medium/High → refer mapping, the camp window, and every threshold reused here.

## Fault injections (each protection removed, its test seen to fail, then restored)

(see the table below, filled in from the runs)

## Verification

(filled in below after the runs)
