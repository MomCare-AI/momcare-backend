# Phase 6: Documents, media and EasyOCR (form pre-fill and lab review)

**Date:** 2026-12-01 · **Status:** In review · **Branch:** `feat/phase-6-documents-ocr` (stacked on Phases 0–5)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 6" (decisions D8, D9, D10, D18, D22, D23). Plan: this document.

## Goal

Documents are uploaded once and read by EasyOCR, so staff and patients type less — and **a person always confirms**:
nothing OCR read is saved without a Save (pre-fill) or a Verify (lab review). Files are private, reached only through
5-minute signed links after a scope check, and every view or download is audited.

## What was built

### 1. Media module (`core/media`, app label `media`)
- **`MediaAsset`**: category (id_document / pregnancy_record / lab_report / other), purpose (prefill / record /
  lab_review), patient, `location` + `organization` denormalised from the patient, `owner` (her account, for what she
  uploads herself), uploader, sniffed MIME type, size, page count, SHA-256 of the stored bytes, sanitised original
  filename, `attached_at` / `expires_at` (unattached uploads), soft delete (`is_deleted`, `deleted_at`, `deleted_by`,
  `deleted_reason` = deleted / expired / no_consent) and `blob_removed_at`. The storage key is `documents/YYYY/MM/<uuid>.ext`
  — no name or other personal data in it. Rows are never deleted.
- **Two owners.** Hospital-owned rows (organization set) are tenant data: RLS fail-closed on `organization_id`
  (`media/0002`), staff views scoped on `organization`. Her own pre-hospital ID upload has `organization` null and
  `owner` = her account (like `PatientProfile`): no hospital session can see it (the policy never matches a null), and
  her views reach it under `bypass_rls()` filtered on `owner = request.user` (the `PatientSelfView` pattern).
- **Upload checks** (`media/validation.py`, on the bytes): magic bytes JPEG / PNG / WebP / PDF only (client
  Content-Type and extension ignored; SVG/HTML/executables refused); images ≤ 10 MB and ≤ 40 megapixels (a
  decompression bomb is refused before decoding); PDFs ≤ 10 pages (counted with **pypdfium2**, added to the main
  dependencies: a ~3 MB pure wheel; it also refuses broken/encrypted PDFs) and ≤ 20 MB; **EXIF stripped** by decoding
  and re-encoding every image with Pillow (added to the main dependencies), orientation applied to the pixels first.
- **Storage** (`MOMCARE_MEDIA_STORAGE`): `default` = the S3-compatible bucket via the existing django-storages settings
  when `DJANGO_STORAGE_*` are set; `database` = Postgres through Phase 1's `DatabaseStorage`; `local` = disk under
  `MOMCARE_PRIVATE_MEDIA_ROOT` (`private_media/`, **outside** `MEDIA_ROOT`, which `config/urls.py` serves under DEBUG).
  Production picks `default` with a bucket and `database` without one (builder's call 1).
- **Signed links** (`media/links.py`): `GET …/file-link/` mints `{url, expires_in: 300, mime_type, filename}` after the
  scope check; the token (Django signing, own salt) names the asset and the user; `GET /media/documents/<id>/?token=`
  streams the bytes through Django from whichever storage (so the bucket stays private). Missing token 401; forged,
  swapped, expired or Phase 1-salt token 404; a soft-deleted document 404 at once. Response headers: `nosniff`,
  `Content-Security-Policy: sandbox`, `Referrer-Policy: no-referrer`, private cache no longer than the link.
- **Audit**: every mint and every download writes an `AuditLog` READ row (resource `media-asset`, the asset id, the
  user the token was minted for); the new `/api/documents`, `/api/document-extractions`, `/api/lab-reviews`,
  `/api/lab-results`, `/api/my-documents`, `/api/my-lab-results` prefixes join the middleware's PHI list.
- **Upload throttle**: 60 uploads per user per hour (`DJANGO_THROTTLE_DOCUMENT_UPLOAD`) on every upload endpoint
  (POST only), and a declared size over 20 MB is refused before any byte is read: each upload is stored and most
  start a job on a one-process OCR worker.
- **Lifecycle**: soft delete via the API (409 if verified lab results came from the document, or a review is still
  pending on it); `cleanup_media` command + hourly beat task `media.cleanup` remove (a) unattached uploads past
  `expires_at` (24 h, `DJANGO_MOMCARE_MEDIA_UNATTACHED_HOURS`) and (b) the bytes of soft-deleted documents after 30
  days (`DJANGO_MOMCARE_MEDIA_DELETE_GRACE_DAYS`); OCR text/fields of a removed file are cleared with it.

### 2. Extraction jobs (`DocumentExtraction`)
- asset, purpose (id_document / pregnancy_record / lab_report), status queued → running → ready / failed, `fields`
  (form key → `{value, confidence, page, box, needs_attention, source_text, note?}`), `lines` (the OCR segments, for
  highlighting), engine, languages, error code + sentence, `started_at`/`finished_at`, `ocr_ms`/`total_ms`.
- Upload with a purpose → **202** + the job; the client polls `GET` every `poll_after_ms` (1500) until ready/failed (D10).
- Runs through Phase 2's `enqueue()` seam as task **`ocr.run_extraction`**, routed to queue **`ocr`** (inline when no
  broker). The worker form loads the job by id under `bypass_rls()`. `run_extraction` never raises: an unavailable
  engine is `failed / ocr_unavailable` with a sentence for the user; a redelivered job (acks_late) is a no-op.
- **Engine interface** (`media/ocr/engine.py`): `EasyOCREngine` (imports easyocr lazily; one warm `Reader` per process,
  CPU, `download_enabled` off unless `DJANGO_MOMCARE_OCR_DOWNLOAD_MODELS=true`, weights from
  `DJANGO_MOMCARE_OCR_MODEL_DIR`) and `FakeOCREngine` (deterministic; reads `MOMCARE_FAKE_OCR_TEXT` or a built-in
  synthetic sample per purpose; every job it runs says `engine: "fake"`). PDFs are rendered with pypdfium2 at 200 dpi.
- **Consent (D22)**: storing a patient's document needs `has_consent(…, "document_storage")` (409 `consent_required`
  otherwise). Pre-fill extraction runs regardless; the upload is held unattached, and the Save decides: with consent it
  is attached, without it the file is deleted at once (`deleted_reason = no_consent`, bytes removed after commit, OCR
  text cleared); never saved, it expires after 24 h.

### 3. Field dictionaries (`media/ocr/parsers.py`, one tested module)
- Segments → rows (vertical-centre grouping, left to right); labels found on the same row up to the next known label,
  or on the next row when printed above the value (CNIC layout; two-column headers take the value in the same column).
- **ID**: name → `first_name` / `last_name` (never "Father/Husband Name"), DOB (day-first), CNIC 5-7-1 → `national_id`
  (13 bare digits formatted and flagged), address → `address_line1` (always needs_attention), phone (Pakistani mobile
  pattern or a labelled number). Values run through the same validators as the forms; a failure sets needs_attention.
- **Pregnancy record**: `pregnancy.lmp`, `pregnancy.edd`, `pregnancy.edd_source` (ultrasound when the EDD line names
  USG/ultrasound/scan, 0.8-certain when only the title says ultrasound report; lmp when the line says so; otherwise not
  set), `pregnancy.gravida`/`para` (G2 P1, G3 P2+0, written out, primigravida), `blood_group` (B Positive, AB -ve, 0+ →
  O+, Rh), the seven risk-factor yes/no fields (only as `label: yes/no`), `first_visit_labs.hemoglobin`,
  `first_visit_labs.blood_glucose` + `glucose_context`.
- **Lab report**: analytes with synonyms — hemoglobin (Hb, HGB, Haemoglobin…), fasting_glucose (FBS, BSF, FPG, Blood
  Glucose (F)…), random_glucose (RBS, BSR…), glucose (timing not stated → context `unknown`), hba1c, ferritin,
  platelets, wbc (TLC…), tsh, creatinine; value, unit, reference range, H/L flags skipped; collection date (report date
  as a flagged fallback); patient name (shown beside her record). Units converted to platform units keeping the
  original value and unit (D23); a missing unit is assumed and flagged; a unit wrong for the analyte is not guessed.
  When the report has a "Result" column header, a value is read only from that column; a number that starts a range
  ("13 - 150") is never taken as her value.
- Confidence = OCR confidence of the row × parsing certainty; needs_attention below
  `MOMCARE_OCR_ATTENTION_THRESHOLD` (0.75).

### 4. The three flows (D9)
- **(a) ID → identity**: web `POST /api/document-extractions/ {file, purpose: id_document}`; app
  `POST /api/my-profile/extractions/ {file}` (also before joining a hospital). Fill, not save. Web Save =
  `POST /api/patients/` with `documents: [...]` (+ `document_storage_consent: true` to record her consent there); app
  Save = `PATCH /api/my-profile/` with `id_document`. Response reports `{kept, removed}`.
- **(b) Pregnancy record → pregnancy**: same web endpoint with `purpose: pregnancy_record`; attached by the same Save.
- **(c) Lab report from home → `LabReview`** (`modules/pregnancy/labs`, app label `labs`): her app
  `POST /api/my-documents/ {file}` (enrolled pregnancy required — D18 — and consent) → asset + OCR job + review + an
  in-app `Notification` (`lab_review_pending`) for her hospital. Pending count in `dashboard-kpis`
  (`workflow.lab_review`) and `GET /api/patients/?workflow=lab_review` (resolved through `importlib`, as the other
  module workflows). The clinician opens `GET /api/lab-reviews/{id}/` (fields + a fresh 5-minute photo link + the
  name printed on the report), corrects with `PATCH`, then **Verify** → `LabResult` rows (analyte, value + unit,
  original value + unit, the report's reference range, collected date, source document, verified_by) and, for
  hemoglobin/glucose, one `VitalReading(source=lab_report, recorded_at = collection date 09:00 clinic time)` — scored
  by the normal `post_save` engine and carried forward to later readings (D7/D20). **Reject** needs a reason, shown to
  her on `GET /api/my-documents/{id}/` (`lab_review.reject_reason`). Staff may upload for a patient
  (`POST /api/lab-reviews/`) and verify straight away. She sees results only after Verify
  (`/api/my-lab-results/`, `/trend/`), never the raw OCR values.
- `VitalReading.SOURCE_LAB_REPORT` is new; the manual reading endpoint accepts only `manual`/`device`, so only a
  Verify can write a lab-report reading.

## Data model

| Table | Change | RLS |
|---|---|---|
| `media_mediaasset` | new | `organization_id` (`media/0002`); org-null rows only via bypass |
| `media_documentextraction` | new | same |
| `labs_labreview` | new | `organization_id` (`labs/0003`) |
| `labs_labresult` | new (never edited/deleted) | same |
| `monitoring_vitalreading` | `source` choice `lab_report` | unchanged |
| `organization_notification` | type `lab_review_pending` | unchanged |

`scripts/verify_rls.py` covers the four tables (fail closed, one hospital) and her hospital-less upload (hidden from a
hospital session, reachable through the bypass).

## Endpoints

Web: `Documents` (Upload Patient Document, List Patient Documents, Get Document, Get Document File Link, Delete
Document), `Document Extraction` (Create Extraction — Onboarding Pre-fill / — Pregnancy Pre-fill, Get Extraction),
`Lab Reviews` (Upload Lab Report for Patient, List, Get, Update Lab Review Fields, Verify, Reject), `Lab Results`
(List Lab Results, Get Lab Trend). Changed: Onboard Patient (`documents`, `document_storage_consent`), Get Dashboard
KPIs (`workflow.lab_review`), List / Search Patients (`?workflow=lab_review`).
Mobile: `My Documents` (Upload Lab Report, List / Get My Document, Get My Document File Link), `My Profile` (Create
Extraction - ID Document, Get Extraction; Update My Profile gains `id_document`), `My Lab Results` (List, Get My Lab Trend).
Permissions: documents, extraction and reading reviews/results = any hospital staff; editing/verifying/rejecting a
review = `IsClinician | IsHospitalAdmin` (as the risk review workflow); `my-*` = the patient, her own rows only.

## Builder's calls

1. **Production storage without a bucket = Postgres (`database`), not local disk.** The brief suggested a local-disk
   fallback. Local disk still exists (`local`, the dev/test default), but in production the OCR worker is a separate
   Railway service that cannot read the web container's disk, and a redeploy wipes it; Phase 1's `DatabaseStorage`
   already solves both at demo scale (D26). `DJANGO_MOMCARE_MEDIA_STORAGE=local` restores the disk fallback if wanted.
   With a bucket (`DJANGO_STORAGE_*`), documents go to the bucket.
2. **OCR worker = same codebase, Python 3.14, queue `ocr`, easyocr in the optional dependency group `ocr`**
   (`uv sync --group ocr`). `uv lock` resolved it in ~6 s from PyPI; web and CI (`uv sync`) do not install it. One side
   effect: the universal lock moved `nvidia-nccl-cu13` (an xgboost Linux dependency already in the main set) from
   2.31.2 to 2.30.7 to agree with torch 2.15; nothing else in the main set changed.
3. **Engine default**: `easyocr` in base/production, `fake` in local and test settings. In production without the OCR
   worker (no Redis today), a job runs inline in `web`, where easyocr is not installed → `failed / ocr_unavailable`
   with a sentence; the form is still usable by hand. Never a fake result in production.
4. **English only** (`['en']`): the spike measured that adding Urdu degraded English (DOB misread, "/" lost), and every
   target field is Latin script/digits even on a CNIC.
5. **Pre-fill uploads are held, not deleted right after extraction**: consent is only known at Save, and "on save the
   document attaches" needs the file. Held at most 24 h, deleted at once by a Save without consent.
6. **Consent for her own ID**: `has_consent(her account, document_storage)` at her profile Save; her pre-hospital
   consents already live on her account (Phase 4).
7. **Lab report upload from her app needs consent (409) and an enrolled pregnancy (403)**; staff upload needs consent
   too. Staff upload does not create the care-team notice (the uploader is the care team).
8. **Verify reading**: one reading per verified report carrying hemoglobin and one glucose (fasting preferred over
   random over unspecified: its timing is known); `recorded_at` = collection date 09:00 clinic time, capped at now.
   No reading (results only, with `reading_note`) when there is no active pregnancy or the sample predates this
   pregnancy (LMP, else EDD − 280 d). Reports over a year old are refused at Verify.
9. **Plausibility at Verify** = the platform's `VITAL_LIMITS` for hemoglobin (2–25 g/dL) and glucose (20–800 mg/dL);
   other analytes only "positive and below 100,000" (typo guard, not a clinical judgement). No clinical thresholds are
   applied to lab values here: `out_of_reference` uses the report's own printed range.
10. **needs_attention threshold 0.75** (configurable). It flags many correct fields (see accuracy) — chosen on purpose:
    a highlighted correct field costs a glance; an unflagged wrong one costs a record.
11. **Reject reason** is a field she reads on her document; Phase 7 adds the notification.
12. **Deleting a document** is any hospital staff role (soft, 30-day grace), refused once it is the source of verified
    results or a pending review.
13. **Unattached pre-fill uploads are never listed** as patient documents; they are reached only through their job.
14. **Fake engine samples and the API-check fixture image are synthetic** (made-up names and values).

## Accuracy (roadmap item 6) — measured with real EasyOCR, on synthetic documents only

`scripts/ocr_accuracy.py` draws documents with Pillow (made-up people and values; four fonts, sizes 24–30 px; half
"phone-photo" degraded: ±1.5° rotation, blur, JPEG quality 60, grey background), runs **real EasyOCR 1.7.2 (CPU,
`['en']`)** in a separate environment (the spike's model files), then scores the parsers field by field against the
ground truth. Three sets:

| Set | Docs | Fields | Correct | Wrong (all flagged needs_attention?) | Missing | Correct but flagged |
|---|---|---|---|---|---|---|
| Tuning set (seed 20261201; parser fixes were made looking at it) | 24 | 128 | 128 (100%) | 0 | 0 | 68 |
| Hold-out (seed 777), first scoring | 30 | 160 | 157 (98%) | 3 (3 flagged) | 0 | 85 |
| Hold-out after the result-column fix (informed by it, so no longer unbiased) | 30 | 160 | 157 (98%) | 2 (2 flagged) | 1 | 85 |
| **Fresh set (seed 4242), scored once, no changes after** | 30 | 160 | **159 (99%)** | 1 (1 flagged) | 0 | 88 |

Per type on the fresh set: ID 44/45, pregnancy record 65/65, lab report 50/50. OCR time per page (CPU, 4 vCPU, warm):
median 2.2 s, max 3.1 s. What real EasyOCR got wrong: "11.5" read as "115" (flagged: implausible), "7.2" as "7.22",
a lone "7" not detected (now left empty rather than taking the range), a phone number one digit short, "G1 P0" read
"G1 PO" and "G4 P1" read "64 Pl" (now handled, flagged).

**Honesty**: these are clean, printed, synthetic layouts. **Accuracy on real documents — creased CNICs, handwritten
ANC cards, stamps, shadows, Urdu text, multi-column lab layouts — is unmeasured.** The figure to show the user is
"99% of fields on synthetic printed documents; every wrong field was flagged; real-world accuracy not yet measured".
About 55% of correct fields are also flagged (EasyOCR confidences on correct text are often 0.5–0.8). A real,
redacted sample set is the next step before any claim. Parser unit tests use OCR-shaped text fixtures, including the
spike's actual misreadings.

## Clinical sources

No clinical threshold is introduced. Numbers that appear:
- Plausibility limits for hemoglobin and glucose: the existing `VITAL_LIMITS` (Phase 1, the frontend's published table).
- Unit conversions (standard SI, not thresholds): glucose mmol/L × 18.016 (molar mass 180.16 g/mol); hemoglobin g/L ÷ 10
  and mmol/L × 1.6114 (AMA Manual of Style SI conversion table, 1 g/dL = 0.6206 mmol/L); HbA1c NGSP % = 0.09148 × IFCC
  mmol/mol + 2.152 (Hoelzel et al., Clin Chem 2004;50:166–174); ferritin pmol/L ÷ 2.247 (AMA SI table); creatinine
  µmol/L ÷ 88.42 (molar mass 113.12 g/mol); cell counts ×10⁹/L = ×10³/µL, per µL ÷ 1000, 1 lakh = 100 ×10³.
- Reference ranges come from each lab's own report, never from us.
**Not reviewed by an obstetrician** — including which analytes feed the risk model (hemoglobin and glucose only, as before).

## Deferred / not built in this phase

- **The OCR worker on Railway** (steps in `DEPLOY.md`) and a **bucket**: user actions. Until then production OCR jobs
  fail with `ocr_unavailable` (no fake results).
- **CPU-only torch**: the CPU wheel index (download.pytorch.org) is blocked from this sandbox, so the lock uses PyPI's
  torch (with CUDA libraries, ~5.6 GB venv). `DEPLOY.md` gives the CPU-index install for the worker; not verified here.
- **Real-document accuracy** (above). Urdu OCR (and normalising ہ/ە) not switched on.
- **PDF metadata** is not stripped (only image EXIF); PDFs are stored as uploaded.
- **Replace document** (upload a new version linked to the old): upload + delete covers it for now.
- **Malware scanning** of PDFs (ClamAV or similar): not built; the type, page and size checks plus serving with
  `Content-Security-Policy: sandbox` / `nosniff` are the protections today.
- **Attaching pre-fill documents** to "Open New Pregnancy" for an existing patient (only onboarding attaches today).
- **Patient notification** of a rejected/verified review (Phase 7); per-person staff targeting of the notice (Phase 7).
- **Highlight boxes for PDFs** are in rendered-page pixels at 200 dpi; the frontend must scale accordingly.
- Moving her app-side ID document onto her clinical record when a hospital onboards her (it stays on her account).

## Verification

- **Tests added (98 collected)**: `core/media/tests/test_parsers.py` (dates day-first, CNIC layout, OCR noise from the
  spike, ANC card, ultrasound report, blood groups, CBC with flags and lakh units, SI conversions, missing/wrong units,
  result-column and range-start rules, father's/husband's name), `test_upload_validation.py` (magic bytes, EXIF and
  orientation, 10 MB, 10 pages, broken files, filenames), `test_documents_api.py` (consent, other hospital 404 on every
  route, signed link works then dies after 6 minutes, forged/swapped/Phase-1 tokens, deleted stops downloading,
  audit rows, cleanup after grace and expiry, storage outside MEDIA_ROOT and no PHI in keys, pre-fill 202 + poll,
  PDF, onboarding Save attaches with consent / deletes without / cannot take another hospital's upload, her ID
  pre-fill hers alone, her profile Save keeps/deletes by consent, unavailable engine fails the job not the request,
  queued path sends `ocr.run_extraction` after commit and the worker form finishes it, upload throttle),
  `labs/tests/test_lab_reviews.py` (her upload: consent, enrolment, notice, nothing on her record before Verify;
  queue/KPI/`?workflow=lab_review` per hospital; photo link beside the fields; 404 for the other hospital on every
  route; her app cannot review; Verify writes results + a lab_report reading scored once; a later reading carries the
  hemoglobin forward; corrections; unit/plausibility/date validation and SI conversion; verify twice 409; pre-pregnancy
  report = results only; source document cannot be deleted; reject reason visible to her only; staff upload and
  verify; results and trend scoped; her results without staff fields; manual endpoint refuses `lab_report`; a
  signed-out session is a clean 401 on her routes).
- **Fault injection** (protection removed → named test fails → restored), all 28 checked this way: staff document
  scoping; staff extraction scoping; consent before storing; link lifetime; token names the asset; deleted document
  stops downloading; download audit row; magic bytes; EXIF stripping; PDF page limit; her extraction owner filter;
  pre-fill upload from own hospital only; her profile upload is hers; no consent → deleted at Save; upload throttle;
  lab review scoping; lab result scoping; her documents filter; her lab results filter; her upload needs consent;
  clinician-only review writes; verify only once; verify plausibility; manual endpoint refuses `lab_report`;
  pre-pregnancy report not a reading; range start is not a value; result column only; father's/husband's name. One
  test passed on its first injection (the father's-name exclusion: the CNIC fixture prints "Name" first) and was
  strengthened with a layout that prints the husband's and father's names first.
- **Bug found by the Postman run and fixed**: her routes first opened the RLS bypass around the whole request,
  so a signed-out (revoked) session failed inside that transaction as a 500. Handlers now enter the bypass after
  authentication (`@her_rows`); regression test added (it failed before the fix).
- `scripts/verify_rls.py`: the four new tables fail closed and scope to one hospital; her hospital-less ID upload is
  invisible to a hospital session and reachable through the bypass (all checks OK).
- **End to end with the real OCR worker**: a local Celery worker in a separate environment with easyocr (the `ocr`
  group's packages) consuming only `-Q ocr`, Redis as the broker, `runserver` with `REDIS_URL`, documents in Postgres
  (`MOMCARE_MEDIA_STORAGE=database`, as production without a bucket), seeded with `seed_api_check`. Over HTTP: staff
  ID pre-fill → 202 `queued` → `ready`, `engine: easyocr`, all five fields correct (first job 6.6 s incl. model load,
  client wait 7.8 s); pregnancy pre-fill → all seven fields correct (2.1 s); onboarding Save with consent → both
  documents kept; her lab report from the app → review ready in 3.3 s, four analytes correct, KPI `lab_review: 1`,
  photo link downloads (200, image/jpeg); Verify → a `lab_report` reading (Hb 11.9, fasting glucose 126.11) scored
  `high`; her `my-lab-results` lists 4; her own ID pre-fill → all fields correct. `manage.py ocr_check` with EasyOCR:
  4 segments, load 4.7 s, read 1.1 s.
- `scripts/api_check/full_local.sh --show-errors`: 204 ok; only the three known ERRs (AI without a key → 503). Every
  new request 2xx except Reject Lab Review (409, runs after Verify on the same review — the correct answer).
- Final checks (all green): `uv run pytest -q --create-db` → **2250 passed, 5 skipped** (98 new); `ruff check .`
  clean; `ruff format` clean on changed files (generated migrations excluded as in the project config);
  `mypy momcare_platform` no issues (535 files); `lint-imports` 2 kept, 0 broken; `makemigrations --check` no
  changes; `scripts/verify_rls.py` all OK.
