# Phase 20: Content management, weekly content, announcements and support desk

**Date:** 2026-12-04 · **Status:** In review · **Branch:** `feat/phase-20-content-support` (stacked on
`feat/phase-19-patient-app`)
**Master design:** `2026-12-03-phases-16-23-design.md` §0–§4 (X6 switches, X10 the content override layer, 4.1 the
new tables' tenancy), §5 (A4 content management with approval, P5 weekly content with Urdu audio, A5 announcements and
support desk), §6 "Phase 20", §7, §8, §9. Roadmap tracker row 20. Plan: this document.

## Goal

Let the platform team reword the platform's content -- tips, a new weekly pregnancy content, consent texts, the
transactional emails, the danger signs' wording, and (deferred from Phase 18) country crisis helplines -- without a
deploy and **without ever being able to break what that content drives**: code defaults always stay, every version
is approved before it is published, and the alert emails, clinical rules, thresholds and danger-sign severities are
not content at all. Give hospitals and NGOs a support desk to reach the platform team, built so that it never needs a
patient's details, and give the platform team announcements to every portal. All three items were built; the cut line
(support desk) was not needed.

## What was built

### 1. The content override layer with approval (A4, X10) -- `core/content` (label `content`)
- **`ContentVersion`** (`content.0001–0002`): one proposed wording of one piece of content, identified by `kind` and
  `key`, numbered per key, with its complete `payload`, its author's note, and the workflow stamps (submitted,
  approved, rejected, published, retired: who and when). **No RLS** (design 4.1): platform content, the same for every
  hospital, written only through the console.
- **Kinds** live in a registry (`registry.py`): each says its fields, its **locked** fields (named so a request that
  sets one is refused with a reason), how a payload is validated, its code default for a key, whether a key without a
  default may be created, and how a version is previewed. Core registers `email_template`, `consent_text`,
  `crisis_helpline` (`core_kinds.py`); the pregnancy module registers `tip`, `weekly_content`
  (`guidance/content.py`) and `danger_sign_text` (`symptoms/content.py`) from their apps' `ready()` -- core never
  imports modules.
- **Workflow** (`services.py`): draft (editable) → submitted → approved (render-tested) → published (render-tested
  again; the key's previous published version is retired in the same transaction) → retired; a retired version can
  be **republished: the rollback**; a draft or a submitted version can be rejected (with a reason). With
  `MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED` (default **False**, D26 / §9 q7) the approver must be another platform
  admin than the author and the submitter. **Every step writes `PlatformAuditLog`** (target `content`, the
  `kind/key vN` label; never the text).
- **Code defaults always stay.** A published version overrides its key only while it **still passes its kind's checks,
  re-run on every read** (`resolve` / `resolve_all`): a version edited by hand in the database, or made stale by a code
  change, is skipped and the default served, with a log line naming the version id only. One indexed query per kind
  per read; no cache, so a publish is visible at once on every web and worker process.
- **Immutability in the database** (`content.0002`, trigger `content_version_guard`): DELETE is refused; once a
  version has left `draft` its kind, key, number, payload and label never change; a published **consent text** never
  leaves `published`. One live override per key (partial unique index), except consent texts.
- **Console** (`/api/platform-admin/content/…`, `PlatformConsoleView`: platform admin, in the bypass): the kinds and
  their keys with published version and pending work; a key's default, effective content and its source; versions
  list / create (fields left out are copied from what is served now, so every stored version is complete) / get /
  edit a draft; submit, approve, reject, publish, retire, preview.

### 2. Email wording (the `email_template` kind)
- `core/common/email_templates.py` is the catalogue of the **overridable** emails, each a subject and body with
  `{placeholder}` slots: the hospital application received / approved / rejected / suspended / reactivated, the
  staff invitation, password reset, the email verification code, the seven NGO application emails, the NGO member
  invitation, her appointment reminder, and the new support-desk reply -- 18 templates. Each lists its placeholders
  (a whitelist) and the **required** ones (an invitation's `{link}`, the reset `{links}`, the `{code}`, an NGO
  rejection's `{reason}`...).
- **The renderer is not `str.format`**: it substitutes bare `{name}` slots from the whitelist and nothing else -- no
  attribute access (`{user.password}` is refused at save), no format specs, no stray braces. A subject is one line.
- Every sender now calls `mail.send_template(key, context, to)`; the conditional parts (a reviewer's note, the app
  link) are built in code and passed as `*_block` placeholders, so **the defaults render byte for byte what the senders
  wrote before** (checked: a snapshot of all 26 variants of the 18 emails before the refactor compared equal after
  it, the NGO invitation's random token aside).
- **At send time** the published override is read in a savepoint; a check failure, a missing context value or any
  database error falls back to the default and logs the version id and key -- **an override can never stop an email**.
- **Locked, not in the catalogue at all** (`LOCKED_EMAIL_KEYS`, refused by name with `code: locked`): the alert emails
  to staff, the family alert email, the family invitation and the ops heartbeat email -- their wording is the P1 /
  Phase 7 / Phase 19 agreement and is tested for PHI.

### 3. Consent texts server-side (`consent_text`)
- Key = the purpose. **New versions only**: a version carries its own id (`version`, unique per purpose and never one
  of the code's ids) and its title and text in English and Urdu; once published it is appended to the purpose's list
  and becomes current, and it can never be edited or retired (API and trigger).
- `consents.text_versions()` / `current_text_version()` = the code's `MOMCARE_CONSENT_TEXT_VERSIONS` (wording in the
  apps) followed by the published versions in publication order (`all_text_versions()`, one query; the code's list
  alone if the table cannot be read). `my-consents` reports the new current version, and recording a consent accepts it.
- `GET /api/meta/consent-texts/?purpose=&language=` -- **public** (she reads it before signing up; the meta throttle):
  every version of each purpose, `source: app` (text null, "held in the MomCare apps") or `source: server` with its
  wording.

### 4. Danger-sign wording (`danger_sign_text`)
- Keys: each sign's code (`label_en`, `label_ur`) and the five advice lines (`advice-emergency|urgent|none`,
  `newborn-advice-emergency|urgent`: `text_en`, `text_ur`). **Locked:** `code`, `severity`, `source`, `phases`.
- An override changes what **she** reads: `GET /api/meta/danger-signs/`, her report's answer (`signs`, `advice`) and
  the notice in her feed. The **alert keeps the code's label** (its reason feeds the locked alert emails and the
  clinical record) and the severity -- and so the alert level -- never comes from content.

### 5. Crisis helplines (`crisis_helpline`, Phase 18's deferred item)
- Key = a country's ISO alpha-2 code (a `geo` country). Payload: an introduction in English and Urdu, 1–5 lines
  (`name`, `number` -- digits, spaces, brackets, dashes, a leading `+` --, `hours`, `note`), **where the number was
  confirmed** (`source_name`, optional `source_url`) and **when** (`verified_on`, not in the future).
- **No code default and no seed**, not even in the API-check data: a number appears only once a platform admin has
  entered and published it. Shown in her screening's crisis support (`support.helplines`, her hospital's country,
  beside her hospital's phone, which is always there) and at `GET /api/meta/crisis-helplines/?country=&language=`
  (any signed-in account; default country: her hospital's).

### 6. Tips (`tip`)
- A key is a seeded `PregnancyTip`'s id (the default) or a new slug for a tip that exists only as content (served
  with a stable id derived from the slug). Overridable: weeks, title and body in both languages, source, order, and
  `active` (`false` hides a tip). `my-tips` and her home's tips read the merged list (two queries); each tip gains
  `key`.

### 7. Weekly content with an Urdu audio slot (P5)
- `WeeklyContent` (`guidance.0004–0005`, no RLS: platform content): one entry per pregnancy week 4–42 and postnatal
  week 1–6 (`stage`, `week`, title and body en/ur, source, optional `audio_ur`). The seed
  (`guidance/weekly_seed.py`) covers the **19 weeks where a named source gives her something to know or do that
  week** (the WHO eight contacts at 12, 20, 26, 30, 34, 36, 38, 40; nausea, IFA, early ultrasound, first movements,
  the 24-week movement awareness and GDM window, side-sleeping from 28, the birth plan, the danger signs, term and the
  signs of labour; postnatal weeks 1, 2, 3 and 6). The other weeks are content work for the console, never filled with
  invented facts: their entry is `null`.
- Her `GET /api/my-weekly-content/` (feature `weekly_content`): this week and next, from her EDD before the birth and
  from the birth date after it (postnatal week = days since the birth ÷ 7 + 1); `?stage=&week=` to browse; before
  enrolment or without dating: nulls and a reason.
- **Audio**: `POST /api/platform-admin/content/weekly_content/{key}/audio/` (multipart). `media/validation.py` gains
  `check_audio_upload` -- **for this console upload only** (`check_upload`, used by every document, photo and lab
  report, still refuses audio): the type by its bytes (an MPEG Layer III frame header, after an ID3v2 tag if any; an
  M4A `ftyp` brand; an Ogg page carrying an Opus or Vorbis stream), at most `MOMCARE_CONTENT_AUDIO_MAX_BYTES` (10 MB).
  Stored as `MediaAsset(category=content_audio, purpose=content)` with no hospital, patient or owner, attached and
  never expiring. The recording lands on a **draft** (a new one from what is served now, or `version`) and goes
  through approval like any text; her app gets a 5-minute signed link, with no access-audit row (it is nobody's
  personal data). No recording exists yet.

### 8. Announcements (A5) -- `core/support` (label `support`)
- `Announcement` (title ≤ 120, plain-text body ≤ 2000 -- anything HTML-shaped refused --, severity info / warning /
  maintenance, audience: portals, optionally roles of those portals, optionally hospitals and/or NGOs, start and end,
  draft → published → withdrawn) and `AnnouncementDismissal` (user-keyed). No RLS (4.1).
- **No fan-out**: `GET /api/announcements/` computes on read the published ones aimed at the caller now (portal; role
  when named; their hospital or NGO when any is named), not dismissed; `POST …/{id}/dismiss/` (idempotent; 404 if not
  aimed at them). The notification feed's shape is untouched (the live portal).
- Console `GET|POST /api/platform-admin/announcements/`, `GET|PATCH …/{id}/` (a draft only), `POST …/publish/`,
  `…/withdraw/`; audited (target `announcement`).

### 9. The support desk (A5)
- `SupportTicket` (requester, the requester's **hospital XOR NGO**, subject, category, priority, status open →
  waiting_on_customer ⇄ waiting_on_platform → resolved → closed, assignee) and `SupportMessage` (body, `from_platform`,
  `is_internal`, redaction stamps); names copied at write (`requester_name`, `tenant_name`, `author_name`), so no
  read joins across a tenant (`support.0001–0002`).
- **RLS**: both tables fail-closed on `organization_id = app.current_org_id OR ngo_id = app.current_ngo_id`, plus the
  console's bypass; a message policy also requires `NOT is_internal` -- **a console note is invisible to every tenant
  session in the database itself**. Messages are append-only: DELETE refused, and the only UPDATE allowed is a
  redaction (body replaced, stamped, once; every other column unchanged).
- Requesters: hospital staff and NGO admins/coordinators (`/api/support/tickets/…`: list, open, get, message, close).
  Scoped to the caller's hospital or NGO before any lookup; a hospital or NGO **admin** sees every request of the
  tenant, anyone else only their own (a colleague's is 404). The tenant never sees an internal note or who at MomCare
  works on it (`assigned: true`, "MomCare support").
- Console (`/api/platform-admin/support/tickets/…`): list with filters, detail with notes, assign (a platform admin),
  reply (→ waiting on customer; the requester is told in-app and by email -- the `support_ticket_reply` template:
  reference and subject only, never the reply), internal note, status, **redact**. Audited (target `support_ticket`;
  the metadata never carries the text).
- **No PHI, by design and enforced:** no attachments; no field links a ticket to a patient, pregnancy or any record;
  the console never resolves an id in a ticket into clinical data; the requester must send
  `confirm_no_patient_details: true` with every new request; every response carries the notice; the text is
  **screened before it is stored** (`support/phi.py`) -- anything shaped like a national-ID number (13 digits, with or
  without the 5-7-1 dashes) for every requester and the console, and for hospital staff an **exact match** against
  their own hospital's patients' MRNs, national IDs, phones (patient record and account) and account emails; the
  refusal (`400 possible_patient_details`, `found: [national_id_number | patient_identifier | patient_email]`) names
  the kind of detail, never the text. Names, dates of birth and descriptions cannot be screened without refusing
  colleagues' names too -- so a slip is **redacted** by the platform team.
- Notifications `support_ticket_created` (every platform admin) and `support_ticket_updated` (the requester; the
  assignee or every platform admin on a requester's reply). Platform admins' accounts belong to no tenant: their rows
  are read at the new console feed `/api/platform-admin/notifications/` (+ `unread-count/`, `{id}/mark-read/`,
  `mark-all-read/`), and the services read their accounts under the bypass.

### Also changed
- Feature switch `weekly_content` (switchable, default on) and the same-named global app key in
  `MOMCARE_APP_FEATURE_KEYS`; a `GATED` row in the Phase 16 gate test.
- `MediaAsset` category `content_audio`, purpose `content` (`media.0009`); `mint_link(..., audited=False)` and the
  download skip the access audit for that category only.
- Notification types `support_ticket_created`, `support_ticket_updated`, target `support_ticket`
  (`notifications.0012`); audit targets `content`, `announcement`, `support_ticket` (`platform_admin.0005`).
- `MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED`, `MOMCARE_CONTENT_AUDIO_MAX_BYTES` (settings, DEPLOY.md).
- Her screening's crisis support carries `helplines`.
- Transfers: no change -- no new table carries her record (the support tables name a tenant, never a patient; the
  coverage test agrees).

## Data model

| Table | Change | RLS | Transfer |
|---|---|---|---|
| `content_contentversion` | new; unique (kind, key, number); one published per key (not consent); a consent version id unique per purpose; trigger: immutable once submitted, never deleted, published consent stays published | **none** (platform content) | — |
| `guidance_weeklycontent` | new; one per (stage, week), week range CHECK; seeded 19 weeks | **none** | — |
| `support_announcement`, `support_announcementdismissal` | new; one dismissal per user | **none** | — |
| `support_supportticket` | new; CHECK exactly one tenant | `organization_id` OR `ngo_id` | not affected (no patient) |
| `support_supportmessage` | new; CHECK an internal note is the platform's; trigger: append-only except one redaction | as the ticket, AND NOT `is_internal` | not affected |
| `media_mediaasset`, `organization_notification`, `platform_admin_platformauditlog` | choice lists widened | existing | — |

## Endpoints

| Method | Path | Who |
|---|---|---|
| GET | `/api/platform-admin/content/` (`?type=`) | platform admin |
| GET | `/api/platform-admin/content/{type}/{key}/` | platform admin |
| GET, POST | `/api/platform-admin/content/{type}/{key}/versions/`; GET, PATCH `…/versions/{id}/` | platform admin |
| POST | `…/versions/{id}/submit\|approve\|reject\|publish\|retire\|preview/` | platform admin |
| POST | `/api/platform-admin/content/{type}/{key}/audio/` (kinds with an audio slot) | platform admin |
| GET | `/api/meta/consent-texts/?purpose=&language=` | anyone (throttled) |
| GET | `/api/meta/crisis-helplines/?country=&language=` | any signed-in account |
| GET | `/api/my-weekly-content/` (`?stage=&week=`) | her (feature `weekly_content`) |
| GET | `/api/announcements/`; POST `/api/announcements/{id}/dismiss/` | any signed-in account |
| GET, POST | `/api/support/tickets/`; GET `…/{id}/`; POST `…/{id}/messages/`, `…/{id}/close/` | hospital staff, NGO admin/coordinator |
| GET | `/api/platform-admin/support/tickets/`, `…/{id}/` | platform admin |
| POST | `/api/platform-admin/support/tickets/{id}/assign\|messages\|status\|redact/` | platform admin |
| GET, POST; GET, PATCH | `/api/platform-admin/announcements/`; `…/{id}/`; POST `…/{id}/publish\|withdraw/` | platform admin |
| GET; POST | `/api/platform-admin/notifications/`, `…/unread-count/`; `…/{id}/mark-read/`, `…/mark-all-read/` | platform admin (own rows) |
| (changed) | `my-tips`, `my-home` tips (`key`, overrides), `meta/danger-signs`, `my-symptoms` (her wording), `my-mental-health-screenings` (`support.helplines`), `my-consents` (current version), every overridable email | — |

Postman: web `Platform Admin — Content` (21), `Support` (5, as the nurse), `NGO — Support` (5), `Announcements` (2),
`Platform Admin — Announcements` (6), `Platform Admin — Support` (11), `Meta` (+ Get Consent Texts, Get Crisis
Helplines); mobile `Announcements` (2), `Weekly Content` (2), `Meta` (the same two). `My Data` and `My Sessions` stay
last. `chain_ids.py` saves the content versions', the console announcement's, the two support requests' and the
first platform notification's ids; the runner runs the hospital folders as the nurse, the NGO folder as its admin and
the console folders as the platform admin. The audio upload sends `scripts/api_check/fixtures/sample_audio.mp3`
(synthetic: an ID3 tag and Layer III frame headers, no sound). The seed adds the nurse's three support requests (one
the console works, one she closes, one redacted) and a published announcement; it seeds **no** helpline.

## Builder's calls

1. **Kinds register themselves** (`content/registry.py`) from the app that owns their code default; core never
   imports modules (import-linter), so tips, weekly content and danger signs register in their `ready()`.
2. **`resolve(kind, key)` returns both languages** (the design wrote `resolve(type, key, language)`): her app already
   receives English and Urdu together (tips, danger signs); an endpoint picks a language where it takes one.
3. **A stored version is complete**: fields left out of a create are copied from what is served now, so a retired
   version can be republished on its own (the rollback) and a reader never merges two versions.
4. **Re-checked on every read, not only at save**: the design's "any runtime failure falls back" is enforced for every
   kind, not just emails, and it covers a hand-edited row or a code change that makes a stored version stale.
5. **No cache**: one indexed query per kind per read; a per-process cache would serve stale (or retired) content on
   other gunicorn and Celery processes after a publish.
6. **A draft is editable (PATCH)**, an addition to the design's endpoint list; from `submitted` the database freezes
   it. **Reject** also applies to a draft (abandoning it); a rejected version is final.
7. **Consent texts: the admin chooses the version id**; it must be new for that purpose (the code's ids included)
   and is copied into a `label` column so the database keeps it unique; versions are current in publication order.
8. **The consent-text endpoint is public** (as the design says: she reads it before signing up), under the existing
   meta throttle; it carries no personal data.
9. **Emails: our own renderer, not `str.format`** (which would let an edited template read object attributes), with
   per-email whitelists, required placeholders and `*_block` placeholders for the code's conditional parts, so the
   defaults stayed byte-identical. **English only**: every email is English today.
10. **The family invitation is locked** with the alert, family alert and ops emails (X10 says "family emails"; its
    wording is Phase 19's agreed text: first name, never her surname or record).
11. **The overridable email list**: the 17 existing ones the design names (invite, reset, verification, hospital and
    NGO decisions, appointment reminder) plus the new support reply. The NGO "verified" email's badge text stays a
    code value (`{badge}`), so the "Verified by MomCare, never Government verified" rule cannot be reworded into it.
12. **Danger-sign overrides change only what she reads**; the alert's reason keeps the code's label (it feeds the
    locked alert email and the clinical record), and severity -- the alert level -- is never content.
13. **Crisis helplines carry their source and the date confirmed, and nothing is seeded** (not even locally): an
    invented or stale crisis number is worse than none; her hospital's phone is always shown. The country is her
    hospital's `country_code`.
14. **Tips: seeded keys are the tip's id**, new tips a slug served with a stable id derived from it, `active: false`
    hides one; my-tips gains `key` (additive).
15. **Weekly content: the table is the code default** (like `PregnancyTip`); the seed covers 19 sourced weeks and the
    rest answers `null` -- one entry per week is the shape, not a promise to invent text. The postnatal week counts
    from the birth date (week 1 = days 0–6), the antenatal week is the gestational week from the EDD.
16. **The recording lives in the version payload** (`audio_ur` = an asset id), so a recording is approved like text;
    the upload endpoint makes the draft (or fills a given draft). The asset never expires and has no hospital,
    patient or owner; its link and download write no access-audit row (platform content, not personal data).
17. **Audio checked on the bytes, deeper than a magic number** for MP3 (a valid Layer III frame header, after an ID3
    tag and its padding), M4A by its `ftyp` brand, Ogg only with an Opus or Vorbis stream; stored unchanged (no
    personal metadata in a platform recording).
18. **`weekly_content` is also a hospital switch** (the design named only the app key, §8), like the Phase 19
    companions: a hospital can turn it off; it is not locked (not a safety feature).
19. **Announcements**: audiences are JSON lists (portals, roles, hospital ids, NGO ids); a role must belong to a chosen
    portal; naming any hospital or NGO restricts the announcement to them; plain text only; a published announcement
    is withdrawn, never edited.
20. **Who opens support requests**: hospital staff and NGO admins/coordinators -- not patients, family members or
    field workers (their questions go to their hospital or NGO), not platform admins (they answer).
21. **PHI enforcement** (the brief asked to say how): a required "no patient details" confirmation, a pattern screen
    for national-ID numbers, an exact-match screen against the requester's own hospital's patients, refusals that
    never echo the text, no attachments, no record links -- and **redaction** (an addition to the design) because names
    cannot be screened. The console's replies are screened for national-ID numbers too.
22. **Internal notes are hidden by RLS as well as by the views**, so a future tenant view that forgets the filter
    still cannot show one.
23. **Names are copied onto tickets and messages**; the tenant reads "MomCare support" for the team and never which
    admin is assigned.
24. **A console notification feed** (addition): platform admins' accounts have no tenant, so no existing feed could
    show them `support_ticket_*`; no email goes to the platform team (no inbox for it exists in settings).
25. **The reply email carries the reference and subject only**, never the reply: a support conversation stays behind
    sign-in.
26. **A requester's reply reopens a resolved request; closed is final** (a new problem is a new request). The
    reference (`T-` + 8 hex) is derived from the id, not stored.
27. **Her data export and account closure are unchanged**: the only row she writes in this phase is an announcement
    dismissal (what her screen hides, not personal data); support requests belong to staff and NGO members.
28. **Defaults are read in one query per kind** (`ContentKind.defaults()`): a whole-kind read (her week, her tips)
    first cost a query per seeded week (33 queries for `my-weekly-content`; now 13, bounded by a test). A recording for
    a week without text is refused (409 `no_content`) before the file is stored, so no orphan is left.
29. **Postman folder names follow the design** (`Platform Admin — Content|Announcements|Support`, `Support`,
    `Announcements`, `Weekly Content`, `Meta → Get Consent Texts`); the NGO's requests got their own `NGO — Support`
    folder (the design lists only `Support`), so the runner can run them as the NGO admin.

## Deferred / not built in this phase

- **The Urdu recordings themselves** (design P5): content work -- a human voice and a review; text-to-speech in Urdu
  would need an external service and key, so it is not a default. The slot is built and tested with a synthetic file.
- **Weekly content for the 26 weeks the seed does not cover**: content work through the console, each with a named
  source; never invented here.
- **Crisis helpline numbers**: to be confirmed with each service and entered by the platform team; none seeded.
- **Urdu review** of the new weekly text and the consent-text example; **obstetric review** of the weekly content
  (both stated in the payloads' notice).
- **Email templates in Urdu** (every email is English today) and an HTML email layout.
- **Overriding other text** the design did not list: the fetal-movement and labour guidance, the screening
  instruments (EPDS must stay verbatim under its licence), the AI prompts.
- **Screening names, dates of birth and free descriptions** in support requests (see call 21); the NGO side is
  screened by pattern only (NGO beneficiaries' identifiers are not matched).
- **Support extras**: attachments (excluded on purpose in v1), SLAs and timers, canned replies, email to the platform
  team, full-text search, merging duplicates.
- **Announcement extras**: push or email delivery, rich text or images, per-announcement read receipts.
- **HTTP Range requests** for the audio download (`FileResponse` streams the whole file; a player that needs seeking
  downloads it first).
- The console and portal screens (frontend repositories).

## Sources and licences

(No network to WHO, NHS, RCOG, ADA or JHPIEGO from the build environment: the references come from the master design's
source register, the existing seeds' constants and the builder's knowledge, listed for the obstetric review's source
check; every sentence served is our own wording -- X15.)

- **WHO**, *Recommendations on antenatal care for a positive pregnancy experience* (2016): the eight-contact model
  (contacts at 12, 20, 26, 30, 34, 36, 38, 40 weeks); rec. **A.2.1** daily oral iron and folic acid; rec. **B.2.4**
  one ultrasound scan before 24 weeks; rec. **D.1** ginger, chamomile, vitamin B6 and/or acupuncture for nausea in
  early pregnancy. CC BY-NC-SA 3.0 IGO: cited, our wording.
- **WHO PCPNC** 3rd ed. (2015): **C14** birth and emergency plan and what to bring; **C15** danger signs.
  CC BY-NC-SA 3.0 IGO.
- **JHPIEGO/MNH**, *Birth Preparedness and Complication Readiness* (2001, rev. 2004).
- **WHO**, *Recommendations on maternal and newborn care for a positive postnatal experience* (2022): at least four
  postnatal contacts (within 24 h, 48–72 h, days 7–14, six weeks), exclusive breastfeeding for six months from the
  first hour, the six-week contact with family-planning counselling. CC BY-NC-SA 3.0 IGO.
- **NHS** (Open Government Licence v3, paraphrased): "Your baby's movements" (first felt around 16–24 weeks; report a
  reduction at once), "Reducing the risk of stillbirth" (sleep on the side from 28 weeks), "Signs that labour has
  begun", "Postnatal depression" (baby blues usually pass within two weeks).
- **RCOG** Green-top Guideline No. 57, *Reduced Fetal Movements* (2011); **ADA** Standards of Care 2025 §2 (GDM
  screening at 24–28 weeks); **WHO** definition of term (37 completed weeks).
- **ISO/IEC 11172-3 / 13818-3** (MPEG audio frame header), **ISO/IEC 14496-12** (`ftyp` box), **RFC 3533 / 7845**
  (Ogg, Opus): the audio checks.
- **Not reviewed by an obstetrician:** the weekly content, the choice of weeks, the danger-sign rewording rules. No new
  clinical threshold, number or questionnaire was introduced.

## Fault injection (each protection removed, its test seen failing, restored and passing)

A script in the build scratchpad (`faults20.py`) applied each edit, ran the named test, restored the file and ran it
again; the three migration faults ran with `--create-db` both times. All 23 failed with the fault and passed restored.
The harness itself was caught once: its first run put `--create-db` after `-p`, so the three migration faults "failed"
because pytest refused the command line, not because of the fault -- the restored runs failing too gave it away; fixed
and re-run.

1. A broken email override not caught at send time → `test_a_broken_published_override_falls_back_to_the_code_default`.
2. Required placeholders not enforced → `test_a_template_that_cannot_be_used_is_refused_at_save` and
   `test_a_template_without_its_required_placeholder_cannot_be_published` (each).
3. Locked emails accepted as keys → `test_alert_family_and_ops_emails_cannot_be_overridden`.
4. A submitted version still editable through the API → `test_the_workflow_order_is_enforced`.
5. A published consent text retirable → `test_a_consent_text_is_published_as_a_new_version_and_never_changes`.
6. The database trigger no longer freezing a submitted version (migration) →
   `test_the_database_keeps_a_submitted_version_immutable_and_never_deleted`.
7. The second-approver rule off → `test_a_second_approver_is_required_when_configured`.
8. A published override not re-checked at read → `test_a_broken_tip_override_falls_back_to_the_seeded_tip`.
9. Danger-sign severity/code/source/phases accepted → `test_codes_severities_sources_and_phases_are_locked`.
10. An "MP3" accepted on its sync byte alone → `test_an_ogg_recording_is_accepted_and_anything_else_refused`.
11. Content audio links audited like personal data → `test_a_weekly_override_with_its_recording_goes_through_approval`.
12. Weekly content not gated by its switch → the Phase 16 gate test (`GATED`).
13. No "no patient details" confirmation → `test_the_requester_must_confirm_there_are_no_patient_details`.
14. National-ID shapes not screened; 15. her hospital's patient identifiers not screened →
    `test_patient_identifiers_are_refused_and_never_echoed` (each).
16. A non-admin seeing colleagues' requests; 17. requests not scoped to the caller's tenant → `test_who_sees_a_request`.
18. Internal notes shown by the tenant view → `test_the_console_answers_notes_and_closes`.
19. Internal notes visible through RLS (migration); 20. platform admins read outside the bypass →
    `test_the_desk_works_and_isolates_under_the_restricted_role` (NOBYPASSRLS role).
21. A message's trigger allowing any update (migration) → `test_a_slip_is_redacted_and_the_database_allows_nothing_else`.
22. Announcements not narrowed to the named hospitals/NGOs → `test_announcements_reach_exactly_their_audience`.

## Verification

- **Tests added: 69** -- `core/content/tests/test_phase20_content.py` (22: console access, kinds and keys, the whole
  workflow with retire and republish and its audit rows, a new version retiring the old, seven templates refused at
  save, a required placeholder re-checked at publication, a broken override falling back with only its id logged,
  the locked emails, preview, the workflow order, the database's immutability and no-delete, the second approver,
  consent texts as new versions only -- public read, `my-consents`, recording the new version, never edited or retired
  by API or SQL --, two consent versions in order, crisis helplines validated and never seeded, fixed list query
  counts), `guidance/tests/test_phase20_weekly_content.py` (12: the seed, her week and the next, the postnatal week
  after a birth, before enrolment, a bounded fixed query count, a recording through approval and its signed download
  with no access-audit row, MP3/M4A/OGG checks and refusals, no orphan recording, her document upload still refusing
  audio, a recording id that must exist, tip overrides / new tips / hidden tips in my-tips and her home, a broken tip
  falling back, bad tips), `symptoms/tests/test_phase20_content_in_her_app.py` (8: danger-sign wording reaching her
  catalogue, report and feed but not the alert; four locked fields; unknown keys; helplines after a self-harm answer;
  **no published row of any key changing an alert or family email**), `core/support/tests/test_phase20_support.py`
  (25: opening a request and the console feed, the confirmation, six refused identifiers never echoed, numbers that
  are not her patients', screened replies, who sees what (admin, colleague, other hospital, NGO, patient, platform),
  an NGO's request, the console's assign / note / reply / email / status / reopen / close, redaction and the database
  allowing nothing else, fixed query counts, announcements' audiences, dismissing / withdrawing / the time window,
  seven refused announcements, console-only writes), `core/support/tests/test_phase20_under_rls.py` (1, as a
  NOBYPASSRLS role: both sides of the desk, the console feed, and the policies' counts per tenant and for an internal
  note), and one `GATED` row.
- Existing tests changed only where a pinned fact changed: the API-check seed's idempotency test (+ the Phase 20 ids).
- `uv run pytest -q -p no:cacheprovider --create-db`: **3475 passed, 5 skipped** (Phase 19: 3406 passed, 5 skipped).
- `uv run ruff check .`: all checks passed; `ruff format` on the changed files; `uv run mypy momcare_platform`: no
  issues (1069 files); `uv run lint-imports`: 2 contracts kept; `makemigrations --check --dry-run`: no changes;
  `manage.py spectacular --validate --fail-on-warn`: 0 warnings.
- **Email defaults unchanged**: a temporary snapshot test rendered all 26 variants of the 18 overridable emails before
  the template refactor and compared them after it -- byte-identical (the NGO invitation's random token normalised).
- `uv run python scripts/verify_rls.py --fresh`: **all checks passed (136 OK; Phase 19: 125)**, including the support
  tables per tenant (hospital A 1, hospital B 1, NGO A 1, unscoped 0, bypass 3), the internal note seen only through the
  bypass, the message and content-version triggers refusing UPDATE/DELETE even under the bypass, a redaction allowed,
  and `content_contentversion`, `guidance_weeklycontent`, `support_announcement`, `support_announcementdismissal`
  without RLS by design.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role), run after the last code
  commit: **616 ok, 29 4xx (the documented set, none new), ERR only the three AI-without-key 503s, no traceback in the
  server log**; every one of the 58 new requests answered 2xx (web Platform Admin — Content 21, Support 5, NGO — Support
  5, Announcements 2, Platform Admin — Announcements 6, Platform Admin — Support 11, Meta 2; mobile Announcements 2,
  Weekly Content 2, Meta 2).
- Against a running server on the API-check database as the restricted role (`exercise20.py` in the build
  scratchpad): the run's Urdu-audio draft for week 24 submitted, approved and published → her `my-weekly-content`
  answers week 24 "Know your baby's movements" with `audio/mpeg`, 1678 bytes, a 300 s link, and the link downloads
  the same 1678 bytes as `audio/mpeg`; `meta/consent-texts` (no sign-in) lists `2026-12-01` (app) and the run's
  timestamped version (server, current), and her `my-consents` reports it current; an alert-email override → 400
  `locked`; an invitation without `{link}` → 400 "Required placeholder(s) missing: {link}."; a support request with a
  CNIC → 400 `possible_patient_details` / `national_id_number`, the number not echoed; a clean one → 201 `T-…` open;
  her crisis helplines → `PK`, `helplines: null`.
- Fault injection: the 23 protections above.
- Not verified here: real recordings in a mobile player (the fixture is synthetic, no sound), the console screens, the
  source URLs (no network; listed for the source check).
