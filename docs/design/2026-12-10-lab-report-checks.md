# Lab report checks: unclear photo, someone else's report (10 Dec 2026)

## Why

A lab report reaches a clinician two ways: she uploads it in her app (`POST /api/my-documents/`), or hospital staff
upload it for her (`POST /api/lab-reviews/`). OCR fills the form, a clinician verifies, and the values reach her record
and her app. Before this change, nothing stopped an unreadable photo or another woman's report from going into a
clinician's queue. The clinician could only reject it by hand.

## What happens now

1. **At upload: the photo** (`core/media/quality.py`, `store_upload(check_report_photo=True)` on both lab upload
   endpoints). A photo that is too small, too dark, blank or blurry gets 400 with a code (`photo_too_small`,
   `photo_too_dark`, `photo_blank`, `photo_blurry`) and a sentence telling the person how to take it again.
   Nothing is stored. PDFs are not photo-checked.
2. **After OCR, before any review: the report** (`modules/pregnancy/labs/checks.py::apply_checks`). It runs on the
   OCR worker through `core.media.signals.extraction_finished`, or in the request when there is no broker
   (`open_review`). It closes the review (`status=rejected`, `reviewed_by` NULL, `auto_check`, `reject_reason`) when:
   - `unreadable`: the file could not be opened, or no text was found;
   - `name_mismatch`: the patient name was read with confidence (>= `MOMCARE_REPORT_NAME_CHECK_MIN_CONFIDENCE`,
     0.75) and shares no word with hers;
   - `no_results`: text was read, but no test result.

   The uploader is asked for a new report: her app's notification, or the staff member's. Nothing from the report is
   stored. A report that passes waits for the clinician as before. Her care team is told about her upload only
   **after** it passes, so they are never sent to a report that has already been sent back.

## The name rule

- Compared word by word, ignoring titles and kinship words (Mrs, Bibi, Begum, W/O, D/O...).
- Two words match if they are the same, or both have 4+ letters and are nearly the same (`difflib` ratio >= 0.8).
  So an OCR slip like "Fatma" for "Fatima" still matches.
- **One shared word is enough.** A married name ("Fatima Bilal" against "Fatima Noor") passes.
- A name read without confidence, or no name at all, is **never** a refusal. The clinician's page says so
  (`name_check`: `match | mismatch | unclear | not_found`).

Known limit: a report printed with only her husband's name ("W/O Bilal Ahmed") is refused. Her own name must be on
it somewhere.

## What is never refused automatically

A failure that is not the photo's fault: OCR service unavailable, an engine error, a document deleted. The review stays
with the clinician, who can fill in the form by hand, as before.

## Photo thresholds (settings, tunable)

| Setting | Default | Meaning |
|---|---|---|
| `MOMCARE_REPORT_PHOTO_MIN_SIDE_PX` | 400 | the shorter side, in pixels |
| `MOMCARE_REPORT_PHOTO_MIN_BRIGHTNESS` | 40 | mean grey level, 0-255 |
| `MOMCARE_REPORT_PHOTO_MIN_SPREAD` | 25 | 1st-99th percentile grey spread (a blank page or full glare is ~0) |
| `MOMCARE_REPORT_PHOTO_MIN_SHARPNESS` | 20 | 99.5th percentile absolute Laplacian ÷ spread × 100, on a ~640 px box-averaged copy |

Calibration was done on **synthetic report pages only**: four page sizes (720×1280 to 3000×4000), two font sizes,
with and without camera-like Gaussian noise (σ 8 and 15). Gaussian blur radius is given as a fraction of the page
width.

| Page | Sharpness score |
|---|---|
| sharp | 97-114 |
| blur 0.1% | 55-83 |
| blur 0.2% | 28-47 |
| blur 0.3% | 19-31 |
| blur 0.4% and more | 9-25, rising with noise |

Dividing by the contrast keeps a dim or low-contrast sharp page above 97. The limit of 20 leaves a fivefold margin
under any sharp page. Heavy blur that slips through (on a noisy photo) is caught by the OCR outcome (`unreadable` /
`no_results`).

**Not yet measured on real phone photos.** Measure a set of real uploads before tightening any threshold.

## Data

- `LabReview.auto_check` (blank | unreadable | no_results | name_mismatch) and `checked_at` (migration `labs.0004`,
  which marks older reviews as checked at their creation).
- API: staff rows carry `auto_check` and `checked_at`; the detail carries `name_check`; her `my-documents` carries
  `lab_review.auto_check` and `upload_again`.
- The portal keeps refreshing a pending review until `checked_at` is set.

## Tests

`modules/pregnancy/labs/tests/test_report_checks.py`: the four photo refusals, from her and from staff; the name cases;
no results; no text; an OCR failure that stays with the clinician; the worker path; idempotency. Fault-injected:
with the name check or the photo check turned off, 11 tests fail.
