# Lab reports: extract vitals as well as tests, and store them (plan, 9 Dec 2026)

Status: **built on branch `feat/lab-report-vitals` and merged into `main` (9 Dec 2026).** Live check: the frontend's `docs/verification-log.md`. The three decisions below were answered
with the recommended options; one claim in the safety notes turned out wrong and is corrected (see "Found while building").

## What was asked

"At this stage of a lab report submitted, the OCR should extract the vitals, and generate and store them."

## Where it stands (evidence)

- `READ` `ocr/parsers.py` recognises **eight tests only** (haemoglobin, fasting/random glucose, HbA1c, ferritin, platelets, white cell count,
  TSH, creatinine). **No vital sign is read at all** (blood pressure, heart rate, respiratory rate, temperature, SpO2).
- `READ` `labs/services.verify` stores one `VitalReading(source=lab_report, recorded_at=collection date)` and **only for haemoglobin and
  glucose** (the risk model's lab inputs, D20). Everything else becomes `LabResult` rows with no reading.
- `SEEN` (server, 9 Dec) the OCR worker is healthy: the 18:13 upload was received at 18:13:29 and the first job after a deploy takes about
  40 s (model load). Two earlier reports were read (113 and 27 lines) and gave 0 results; fixed for the A1c case in `647a9ad`.
- `SEEN` (your screenshot) the report now being tested is a hospital summary table with **two columns, Admission and Discharge**, vitals
  (heart rate 96 / 62, respiratory rate 36 / 18, blood pressure 236/109 / 154/58), labs with the unit **inside the label** ("Hemoglobin
  (g/dl)"), and many tests the system does not know (BNP, BUN, troponin, blood gas, ECG, echo).
- `INFERRED` with today's parser that report gives at most haemoglobin and creatinine, from the first (Admission) column, flagged "unit not
  read"; no vitals, and the Discharge column is ignored. Not run against the real picture.

## The plan

**1. Parser (`ocr/parsers.py`)**
- Read the unit from the label's brackets ("Hemoglobin (g/dl)") when none follows the number.
- New vital analytes: blood pressure (a pair `236/109`, both numbers or neither), heart rate, respiratory rate, temperature (°C or °F, stored
  °F as now), SpO2. Plausibility from `VITAL_LIMITS` (the one table), out of range = flagged, never silently dropped.
- Columns: a row with several values (Admission / Discharge) takes one value by a stated rule (decision 2) and puts the others in the row's
  note, so the clinician sees what was left out.
- Keep the existing rule: a row is read only if it **starts** with a known name; look-alike letters are flagged.

**2. Store (`labs/services.verify`)**
- The one reading a Verify makes carries the vitals as well: `systolic`, `diastolic`, `heart_rate`, `respiratory_rate`, `temperature`,
  `spo2`, beside haemoglobin and glucose. Same `source=lab_report`, same `recorded_at`, same transaction; scored by the normal signal.
- The numbers also stay as `LabResult` rows (the record of what the report said).
- The manual reading endpoint still refuses `source=lab_report`; a patient still cannot create a reading.

**3. Screens**
- The review screen's list of tests gets the new vitals (label, unit, usual range); nothing else changes.

**4. Tests and gates** (the repo's rules): parser tests on OCR-shaped lines including this report's layout; verify integration test (one
reading, vitals present, scored once); RLS and scope unchanged; fault-injection for every protection; query-count test untouched;
`spectacular --fail-on-warn` at zero; Postman collection and `CLAUDE.md` updated.

**5. Ship**: branch, full suite, merge, then redeploy `web` and `ocr-worker`; check live with a real upload.

About a day of work.

## Safety notes (why these are decisions, not details)

- A reading stored from a report is **scored like any other**. Scoring is by `recorded_at`, so an old report never replaces her current risk,
  but if it is her newest data a high blood pressure can raise an alert and send the usual emails. That is the same behaviour glucose and
  haemoglobin from a report already have; it now also applies to blood pressure.
- Two-column reports mean two moments. Storing the wrong column would put a number on her record that was true on another day.
- OCR is unmeasured on real documents (Phase 6 note); this report is a photo of a typeset table, which is the easy case.

## Decisions (answered 9 Dec 2026, all as recommended)

1. **When is it stored?** After the clinician presses "Verify and add to her record". Nothing OCR-read is saved before that.
2. **Two columns (Admission / Discharge): which value?** The latest column; the other value is quoted in the row's note.
3. **May a vital stored from a report raise an alert?** Yes, as scoring works, **only if it is her newest reading** (see below: this
   needed a code change, because it was not true).

## Found while building (a correction)

I wrote above that an old report "never replaces her current risk" and "can raise an alert only if it is her newest data". The first half is
true (`current_risk()` goes by `recorded_at`). The second half was **false**: `sync_alert_for` raised an alert for any actionable
assessment, so a report from 5 days ago with a blood pressure of 170/115 raised a **High** alert (clinician notified, family emailed) while
she had a normal reading from today. Haemoglobin and glucose from a report already behaved that way; vitals make it more likely.
Fix, scoped to report readings only: `alerts.services.is_superseded_report_reading` (a `lab_report` reading with a newer reading of hers)
neither raises nor sharpens an alert; it is still scored and kept, and Verify says so in `reading_note`. Tests: raise on a current
report, no alert for an older one, no sharpening of a live alert; each fails without the guard (fault-injected).

## What is not known

- No real photo has been read with these rules: only OCR-shaped text. The Admission/Discharge layout was built from the user's screenshot
  of one hospital summary, not measured on EasyOCR output of it.
- Which column is "latest" is by header word (Admission < Discharge, Previous < Current), then right-most. A header the list does not
  know (a date, "Day 3") is not treated as moments and the first number is read, as before.
- Pregnancy-record onboarding (`parse_pregnancy_record`) shares the row parser; it still takes only haemoglobin and glucose from it.
