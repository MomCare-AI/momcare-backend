# Her AI assistant (patient app), design

Date: 21 Dec 2026. Status: **approved 21 Dec 2026** (decisions below); **built, not yet merged** (21 Dec 2026).
Branch: `patient-assistant` (from `main` at `d5b67d3`).

Deviations and additions made while building (`modules/pregnancy/assistant`):

- **Self-harm is checked before danger signs** (the list below has them the other way): a question naming both gets
  `crisis`, with the matched signs listed in its `danger_signs`.
- **Two throttle scopes**: `assistant` (10 a day, a rolling 24 hours) and `assistant_burst` (5 a minute). The view
  counts a question itself, after the feature switch, the 500-character check and her consent, so a refused or invalid
  request never uses her day; a question answered with `danger_sign` or `crisis` does count.
- **The status GET is not gated**: it answers 200 with `enabled: false` when the switch is off, so her app can say why;
  the ask is gated (403). Only once she is enrolled (see decision 2, revised), then only her
  hospital's switch (the same rule `FeatureGatedView` applies to every her-app feature; the app's `features` map is
  global AND hospital, as for the others).
- **Her own first and last name are also stripped** from the question (whole words), besides phone, email and ID shapes.
- **Postnatal week**: after the birth the number sent is the week after the birth (week 1 = days 0-6), not a gestation
  frozen at the birth. Unknown dating or before enrolment: phase and week are left out.
- **The catalogue's advice is shown without "Your care team has been told."**: a question is not a report, nobody is told.
- **Extra fields**: GET also returns `consent_purpose`, `daily_limit`, `max_question_length`; every ask response also
  returns `language`; `crisis` returns `help: {helplines, hospital}` (`hospital` = her hospital's name and phone once
  enrolled, else null).
- The dose rule is strict as specified: a gram amount of a food ("60 g of protein") is also `not_answered`.

## Why

Her app has an assistant sheet that is not connected (`mobile-saleha/lib/features/assistant/assistant_sheet.dart`).
The server has no assistant she can ask: the only AI text about a patient is the staff summary, which she never sees.
This adds one endpoint that answers her general pregnancy questions, with the safety rules below built into the
server, so the app cannot skip them.

## What it is, and is not

- General pregnancy information in plain words, in English or Urdu.
- **Never** a diagnosis, never a change to a medicine, never a dose, never a reading's meaning for her. Those stay with
  her care team. Every answer carries a fixed note: general information, not medical advice.
- **Not reviewed by an obstetrician**, like every other clinical text here (CLAUDE.md). It must never be described
  as medical advice.
- Nobody on the hospital side reads her questions: there is no history, no staff view, no alert from a question.
  Urgency goes through the danger-sign check and SOS (the rule from her notes and instructions: "nobody watches
  that channel").

## Endpoints (her app only, `IsPatient`)

| Method | Path | Does |
| --- | --- | --- |
| GET | `/api/my-assistant/` | `{enabled, consent: granted|withdrawn|never_asked, questions_left_today, disclaimer}` |
| POST | `/api/my-assistant/ask/` | `{question, language?}` → `{kind, answer, danger_signs?, help?, disclaimer}` |

`kind` is one of:

- `answer`: the model's answer, after the output checks.
- `danger_sign`: her words named a danger sign. **No AI call**. Returns the matching catalogue codes and the
  catalogue's own advice, and the app shows "Check your danger signs" + SOS.
- `crisis`: her words mention harming herself. **No AI call**. Returns the published crisis helplines for her
  country (`crisis_helpline` content, none seeded) and "contact your care team now".
- `not_answered`: the answer failed an output check (a dose, a diagnosis). Returns a fixed sentence: "Please ask
  your care team about this."
- `unavailable`: no API key, the provider failed or timed out. A plain sentence, **never a 500**.

## Safety, in the order the server runs it

1. **Who and whether**: her account only; feature switch `ai_assistant` (her hospital's switch once enrolled, the
   app-wide `MOMCARE_APP_FEATURES_ENABLED` before); 403 `feature_disabled` when off.
2. **Consent** (D22): new purpose `ai_assistant` ("Send her questions to an AI model to answer them"), checked on
   every ask with `has_consent()`; never asked = no → 409 `consent_required`. Her consent screen already lists purposes
   from the server.
3. **Limits**: 500 characters per question; throttle scope `assistant` per account: 10 a day, 5 a minute (429).
4. **Danger signs first**: the question is matched against the danger-sign catalogue's labels (en + ur) and a short
   keyword list per sign (`assistant/screening.py`, pure, tested sign by sign). A match never reaches the AI.
5. **Self-harm words** → `crisis`, never reaches the AI.
6. **Identity stripped**: phone numbers, emails and national-ID shapes are removed from the question before sending
   (`support/phi.py`'s patterns, reused, not copied). Her name is never sent.
7. **What is sent**: a fixed system prompt + her question + her phase (antenatal/postnatal) and gestational week as a
   number. Nothing else: no name, no hospital, no reading, no risk, no notes. A test captures the outgoing payload.
8. **Output checks** (`assistant/checks.py`): a number with a dose unit (mg, mcg, g, ml, IU, tablets, units) or
   diagnosis phrasing ("you have …", "you are suffering from …") → `not_answered`. The model is also told to reply
   with a fixed token when it thinks the matter is urgent; the server turns that into `danger_sign` with no codes.
   Answers are cut at a fixed length.
9. **Metering**: every call inside `ai_usage("assistant", organization_id)`; usage rows never hold text.
10. **Nothing stored**: no question or answer is saved, logged or sent to Sentry (request logs print the path only).

## Model

`DJANGO_MOMCARE_ASSISTANT_MODEL`, default the platform's summary default (`google/gemini-2.5-flash-lite`), through
`openrouter_client.generate`, timeout 15 s, one attempt.

## Tests (each proved by breaking its code first)

Consent refused / never asked; feature off; a staff account / family account refused; throttle; each danger-sign
match makes no AI call; self-harm makes no AI call; the outgoing payload has no name, email, phone or national ID;
a dose in the answer becomes `not_answered`; provider down → `unavailable` with 200; Urdu question gets the Urdu
fallback texts; OpenAPI stays at zero warnings; query count fixed.

## The app (after the server is merged and live)

Connect the sheet: ask for consent the first time, send, show typing/loading, and show each `kind` its own way
(`danger_sign` → danger-sign check + SOS, `crisis` → helplines + call care team).

## Decisions (owner, 21 Dec 2026)

1. Daily limit: **10 questions a day** per woman (and 5 a minute).
2. Before enrolment: ~~allowed under the app-wide switch~~ **revised the same day: enrolled women only, a fixed rule in
   the code** (`assistant/api/views.py::is_enrolled`): before enrolment `ask` answers 403 `enrolment_required` and the
   status says `enrolled: false, enabled: false`, whatever `MOMCARE_APP_FEATURES_ENABLED` lists.
3. Her gestational week (a number) and phase **are sent**; nothing else about her.

## Revision, 26 Dec 2026

The daily amount is now 3 questions, 30 with MomCare Plus, and danger-sign and crisis questions are answered before
any limit and never counted: `2026-12-26-momcare-plus-design.md`.
