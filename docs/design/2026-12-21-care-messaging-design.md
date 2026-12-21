# Care messaging: safe two-way messages between a patient and her care team

Date: 21 Dec 2026. Status: built (`momcare_platform/modules/pregnancy/messaging`, label `messaging`).

## Why, and what changed

Until now she could never write to her care team. Replies to care-plan notes and instructions were refused on
purpose: nobody watched that channel, and a worrying message left unread is worse than no channel at all. Urgency
went (and still goes) through her readings, her danger-sign report and SOS.

On 21 Dec 2026 the owner chose **"safe messaging"**: she may write, under five safeguards that answer the reason the
channel was refused.

| # | Safeguard | Where it lives |
|---|-----------|----------------|
| 1 | Enrolled women only, behind a hospital feature switch | `HerMessageBase.initial` (403 `enrolment_required`), feature `care_messages` (403 `feature_disabled`) |
| 2 | Every message of hers is owned by a named person, with a 24-hour reply target; overdue is visible | one open `ClinicalTask(source="message")` per conversation; `due_at`; inbox `overdue`; `dashboard-kpis` |
| 3 | Danger words never just sit: flagged urgent, the team told at once, her app shows the danger-sign card | `services.screen` (the assistant's `screening.py`, imported); `care_message_urgent` notice; `show` in her response |
| 4 | "For anything urgent use SOS" is part of the API's status text | `status.urgent_notice` on `GET /api/my-messages/`, and every send's `notice` |
| 5 | No message text ever goes into email, push, a notification, a task, logs or Sentry | fixed notification wording; tested with a marker string across notifications, the outbox, tasks and captured logs |

## Decisions

### Ownership: a `ClinicalTask`, not an `assigned_to` on the message

Her open messages are one piece of work, so they open (or join) **one** open task of her conversation:
`ClinicalTask(source="message", source_code="care_message")`, guarded by the partial unique index
`one_open_message_task_per_patient` and by locking her patient row while a message is stored.

- Assigned to her pregnancy's **care manager, else provider, else nurse** (active, at her hospital), else nobody. An
  unassigned task is seen by the hospital administrators, who are then the ones notified (`recipients.care_team`
  falls back to them).
- `due_at` = 24 hours after her oldest open message; an urgent message raises the task to `urgent` priority.
- Closing: a staff reply, `messages/handled/`, or completing the task in the task inbox (`complete_task` calls
  `messaging.services.handled_by_task`) closes every open message and the task together. **Cancelling a message task is
  refused** (409 `message_task`): her message is answered or handled, never dropped.
- Title and detail are fixed words ("Reply to ‹name›'s message"): never her text.

Why: the task inbox, its assignment, reassignment and due dates already exist and are what clinicians watch; a second
ownership mechanism on the message would split "my work" in two. The task is created even when the `clinical_tasks`
switch is off (the inbox of messages shows the owner from it); switching tasks back on shows the open ones.

### Urgent messages raise no Alert

A danger word flags the message and notifies the whole care team in-app at once, but it does not start the alert
ladder: free text is screened by a deliberately over-matching keyword list (`assistant/screening.py`), and an alert
from a false match would erode the ladder. Her app is told to show the danger-sign card (`show: "danger_sign"`, with the
catalogue rows) so she files the real report, or SOS. Self-harm words get `show: "crisis"` with the assistant's crisis
help (`crisis_help`: her country's helplines from the content layer, none seeded, and her hospital's phone). The staff
notification for self-harm never names the reason; the portal shows `urgent_reason` to staff.

### Transfer: kept with the sender

A conversation is the sender's staff work record (`transfers.services.KEPT_WITH_SENDER`). At acceptance her open
messages there are closed as `transferred` (no `handled_by`) and her open message task is cancelled with her other open
tasks. The sender no longer reaches her (her patient row has moved); the receiver starts a new conversation; her app
shows the conversation at her current hospital. Her data export reads by her patient row under the bypass, so it holds
every message from every hospital.

### Discharge and the end of the episode

Sending needs her open pregnancy (as her other monitoring features do, D18): postnatal messages are allowed until
discharge; after discharge `POST` answers 403 `enrolment_required`, while `GET` still shows her history
(`status.can_send: false`). Staff may still write to her while she is their patient (a team message to a discharged
mother has no pregnancy).

### Account closure and data rights

Messages are part of her clinical record: account closure keeps them (nothing deletes them; the table refuses DELETE).
Her data export has a `care_messages` section, as her app shows it: never the urgency flag, a handling note or who
handled it.

## Model

`CareMessage` (UUID pk, timestamps): `organization` (RLS), `patient`, `pregnancy` (nullable), `direction`
(`from_patient` | `from_team`), `author` (NOT NULL: prefetched, never joined), `text` (1-1000, also a DB CHECK),
`urgent` + `urgent_reason` (`danger_sign` | `self_harm` | ""), `danger_codes` (catalogue codes only),
`read_by_patient_at`, `due_at`, `handled_at` / `handled_by` / `handled_how` (`reply` | `marked` | `task_completed` |
`transferred`) / `handled_note`, `task`, `client_id` (unique per patient when set).

Database rules (`messaging.0002`): RLS fail-closed on `organization_id`; a trigger refuses DELETE and any UPDATE except
`organization_id`, the read and handled stamps and `updated_at`, and each stamp only once. CHECKs: only her messages
carry urgency, a due time or handling; urgent ⇔ a reason; handled ⇔ a `handled_how`.

## Endpoints

All under `/api/` (and `/api/v1/`). Pagination envelope `{count, page, page_size, total_pages, next, previous,
results}`; conversations are **newest first** (page 1 = the latest; the app reverses for display).

### Her app (patient accounts; enrolled only)

`GET /api/my-messages/?language=en|ur&page=` →

```json
{
  "count": 2, "page": 1, "page_size": 25, "total_pages": 1, "next": null, "previous": null,
  "results": [
    {"id": "…", "direction": "from_team", "from": "care_team",
     "author": {"name": "Dr Sara Ali", "role_label": "Doctor"},
     "text": "…", "created_at": "…", "read_at": null, "answered": null},
    {"id": "…", "direction": "from_patient", "from": "you", "author": null,
     "text": "…", "created_at": "…", "read_at": null, "answered": true}
  ],
  "status": {
    "enabled": true, "can_send": true,
    "urgent_notice": "For anything urgent use SOS, or report a danger sign in the app. …",
    "reply_target_hours": 24, "messages_left_today": 19, "daily_limit": 20, "max_length": 1000, "unread": 1
  }
}
```

`POST /api/my-messages/` `{"text": "…", "client_id": "uuid?", "language": "en|ur?"}` → 201 (200 + `sync_status:
"duplicate"` for a replayed `client_id`, nothing sent again, not counted):

```json
{
  "message": {"id": "…", "direction": "from_patient", "from": "you", "author": null, "text": "…",
              "created_at": "…", "read_at": null, "answered": false},
  "sync_status": "created",
  "show": "danger_sign",
  "notice": "What you wrote may be a danger sign. … report it through the danger-sign check in the app, or press SOS.",
  "danger_signs": [{"code": "severe_headache_blurred_vision", "label": "…", "severity": "emergency"}],
  "help": null
}
```

`show` is `null` (notice: "sent, reply within 24 hours, for anything urgent use SOS"), `"danger_sign"`, or `"crisis"`
(then `help` = `{"helplines": …, "hospital": {"name", "phone"}}`, the assistant's shape). Errors: 400 (text empty, over
1000 characters, unknown field), 403 `enrolment_required` (no open pregnancy) / `feature_disabled`, 429 (20 a day, 5 a
minute per account; only a message about to be stored counts).

`POST /api/my-messages/read/` → `{"marked": n}` (the team's unread messages).

### Hospital staff

Admin: the whole hospital. Provider, nurse, care manager: patients at their branches, plus any woman whose active
pregnancy has them on its care team or whose open message task is theirs. Patient, NGO, family and platform accounts:
403 (no superuser bypass). Another hospital's or another branch's patient: 404.

`GET /api/care-messages/inbox/?status=open|overdue|urgent|handled&location=&page=` (default `open`; a `location` outside
one's branches is 400) → one row per conversation, urgent first, then overdue, then the oldest due (`handled`:
conversations with nothing open, latest first):

```json
{"count": 1, "page": 1, "page_size": 25, "total_pages": 1, "next": null, "previous": null, "results": [{
  "patient": {"id": "…", "name": "Ayesha Khan", "mrn": "…", "location": {"id": "…", "name": "…"}},
  "open_count": 2, "urgent_count": 1, "overdue_count": 0, "oldest_due_at": "…", "overdue": false,
  "last_message_at": "…",
  "last_message": {"id": "…", "text": "first 140 characters", "created_at": "…", "urgent": true,
                   "urgent_reason": "danger_sign", "danger_signs": [{"code": "…", "label": "…", "severity": "…"}]},
  "has_open_self_harm": false,
  "open_danger_signs": [{"code": "…", "label": "…", "severity": "…"}],
  "owner": {"staff_id": "…", "name": "…"}, "task_id": "…"
}]}
```

`urgent_reason` is `danger_sign`, `self_harm` or null. `danger_signs` and `open_danger_signs` (the distinct signs across
her OPEN urgent messages) are catalogue rows, never her words; `has_open_self_harm` is true while any open message of
hers was flagged self-harm. Fixed query count: the flags are aggregates, the signs one query for the page.

`GET /api/patients/{id}/messages/` → the envelope of staff message rows plus `patient` (the inbox's patient object +
`phone` (her contact phone, null when blank) + `has_app_account` -- both already on `GET /api/patients/{id}/` for any
staff member of her hospital), `open_count`, `owner`, `task_id`. A staff row:

```json
{"id": "…", "direction": "from_patient", "author": {"id": "…", "name": "…", "role": "patient", "role_label": "Patient"},
 "text": "…", "created_at": "…", "pregnancy_id": "…", "urgent": true, "urgent_reason": "danger_sign",
 "danger_signs": [{"code": "…", "label": "…", "severity": "…"}], "due_at": "…", "is_open": true, "overdue": false,
 "handled_at": null, "handled_how": null, "handled_by": null, "handled_note": "", "read_by_patient_at": null,
 "task_id": "…"}
```

`POST /api/patients/{id}/messages/` `{"text": "…"}` → 201 `{"message": <staff row>, "handled": n}`: a reply; handles
her open messages (`handled_how: "reply"`), completes the task, tells her in-app "Your care team sent you a message."
(type `care_message_reply`, target `care_message`, never the text).

`POST /api/patients/{id}/messages/handled/` `{"note?": "…"}` → `{"handled": n}`; 409 `nothing_open`.

`GET /api/patients/dashboard-kpis/` adds `care_messages_open`, `care_messages_overdue` and `care_messages_urgent`
(conversations in the caller's reach -- open, past the 24-hour target, with an open urgent message; `null` when the
switch is off; three queries whatever the volume).

### Notifications (in-app only)

| Type | To | Text |
|------|----|------|
| `care_message_received` | the owner, else her care team (else admins) | "New message from ‹name›. Please reply within 24 hours." |
| `care_message_urgent` | her whole care team + the owner (else admins) | danger sign: "Urgent message from ‹name›: it may describe a danger sign (‹catalogue labels›). Contact her now."; self-harm: "Urgent message from ‹name›. Contact her now." |
| `care_message_reply` | her | "Your care team sent you a message." |

Staff notices target `patient` (the portal opens her conversation); hers targets `care_message`.

## Tests

`messaging/tests/test_care_messages.py` (API level, real Postgres): ownership and the 24-hour target; owner order; no
care team; one task per conversation; danger sign → urgent, card, team told, no Alert, no symptom report; self-harm →
crisis; status text; length; `client_id` replay; both throttles; enrolment (before; after discharge); switch off (and
KPIs null); every refused role; another hospital, another mother; branch reach (including the task owner); inbox order
and filters; reply; handled; completing / cancelling the task; no text in notifications, the outbox, tasks or logs;
RLS by probe role (each hospital, no tenant, an NGO session); the whole flow under the restricted role; append-only
trigger (text, urgency, delete, re-handling, un-reading); transfer; data export; fixed query counts for the inbox, both
conversations and the KPIs. Plus the feature-gate table (`GATED`) and the pinned KPI shape.

Not reviewed by an obstetrician: the danger-word list is the assistant's, the 24-hour target is the owner's choice.
