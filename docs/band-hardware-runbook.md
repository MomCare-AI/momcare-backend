# Band hardware runbook (Phase 15)

For the team that has a real band (or a candidate smartwatch) in hand. The backend side is built
(`docs/design/2026-12-01-phase-15-band-integration-design.md`); what is left is collecting data. Nothing below
has been done yet: no hardware was available when the code was written, and **no band model is validated**.

Three jobs, in this order:

1. **Connect** the band through the Flutter app to the existing endpoints, reporting versions.
2. **Measure the window rule** on raw per-second recordings (no patients needed).
3. **Calibrate against a cuff** in clinic, then decide whether the model/firmware goes on the approved list.

None of the thresholds here has been reviewed by an obstetrician or a clinical engineer. That review is
required before any band reading is used clinically.

---

## 1. Connect the band (app team)

The app talks to the Phase 5 endpoints (mobile Postman collection, folder **My Device**):

| Step | Request | Phase 15 addition |
|---|---|---|
| Pair | `POST /api/my-device/pair/ {serial_number}` | send `firmware`, `hardware_version`, `app_version` |
| Status ping | `POST /api/my-device/status/ {battery_pct, connected}` | the same three version fields |
| Upload | `POST /api/my-device/windows/ {windows: [...]}` | top-level `device: {firmware, hardware_version, app_version}` |

- Versions: exactly as the vendor SDK reports them (`"2.4.1"`, `"rev C"`), 1-64 ASCII letters/digits with
  `space . _ + ( ) -` inside. The firmware string is compared **exactly** against the approved list, so never
  reformat it.
- A version change is recorded on the band's history (`version_changed`, visible on `GET /api/devices/{id}/`).
- Each stored window records the firmware reported with its upload (`device_firmware`). If the band buffers
  windows across a firmware update, upload the old buffer **before** reporting the new version.
- Temperature is sent in °C (stored °F). **Open decision before any band temperature is used:** a wrist sensor reads
  skin temperature, several degrees below core; the safety net's < 35.0 °C line would fire on normal windows
  (Phase 5 design doc, Deferred). Either the vendor's validated skin→core conversion is applied, or band
  temperature is excluded from the safety net — a clinical decision.
- Stress and activity: map the vendor's measures to the model's 0-10 scales as the Phase 5 design doc proposes
  (vendor 0-100 ÷ 10), **after** reading the vendor's documentation of what the measure is.

Check: register the band at a test hospital with its catalogue model, pair it from a test account, upload an hour,
and confirm on the web `Devices → Get Device` that `firmware`, `hardware_version`, `app_version` and the readings'
coverage look right.

## 2. Measure the 5-minute window rule (bench, no patients)

The paper's rule — a window's value is the **median** of its usable seconds, and only when **at least 150 of 300**
are usable — was never tested on band data. Measure it.

### What to record

- The band's **raw per-second stream** (not the app's windows): one row per second, from the vendor SDK.
- Wherever possible, a **reference recorded at the same time, second by second**: a chest-strap ECG or a bedside
  monitor for heart rate, a clinical pulse oximeter for SpO2, a capnograph/monitor for respiratory rate. Synchronise
  the clocks (note the offset if you cannot).
- Volunteers (staff, consenting adults first; pregnant women only under an approved protocol), in the situations
  that matter: sitting, walking, sleeping, household work, the band worn loose and tight. Note each situation's start
  and end time.
- At least a few hours per situation; a full day and night per volunteer for coverage.

### File format

CSV with a header (or JSON: a list of objects with the same keys):

```
timestamp,heart_rate,spo2,temperature,respiratory_rate,ref_heart_rate
2026-12-01T09:00:00+05:00,84,98,33.9,16,83
2026-12-01T09:00:01+05:00,,98,33.9,16,84
```

- `timestamp`: ISO 8601 **with a time zone**, or Unix epoch seconds. Convert milliseconds first.
- `temperature` in °C. Units as the band reports: bpm, %, breaths/min.
- Empty / `null` / `NA` / `NaN` = a missing second. Two rows in one second: the first is kept (counted).
- `ref_<vital>` columns are optional, one per reference device. Other columns are ignored (and listed).

No names, no patient identifiers in these files.

### Run it

```bash
uv run python manage.py replay_band_recording recording.csv                 # summary
uv run python manage.py replay_band_recording recording.csv --json --per-window > report.json
uv run python manage.py replay_band_recording recording.csv --align first   # windows from the first second
```

It replays the file through the **same functions the server uses on every upload** (`ingestion.window_value`,
`ingestion.summarise_window`) and touches no database. To try the tool before real data exists:
`--write-simulated /tmp/sim.csv --scenario sensor_dropout` writes a simulator recording (synthetic: it proves the
tool works, nothing about a band).

### What to read in the report

- `coverage_pct` per vital: the share of full windows that give a value. Partial windows at the file's edges are
  excluded (`edge_excluded`), so a recording that starts mid-window does not look like a dropout.
- `usable_seconds` (min / p10 / median): how close windows run to the 150 line.
- `threshold_sweep`: windows that would pass at 100 / 150 / 200 / 250 usable seconds — how sensitive coverage is to
  the line.
- With a reference: `window_median_minus_reference` and `window_mean_minus_reference` (bias, SD, Bland-Altman 95%
  limits, mean absolute difference): whether the median really beats the mean on real seconds, and the band's
  window-level error.

### What counts as "the rule holds"

There is no pre-agreed pass line; write down the result and decide with the clinical lead. A starting point for that
discussion, not a standard: coverage high enough that the 4-hour "no data" notice is rare when she wears the band
properly; window-median error against the reference small compared with the safety-net thresholds' spacing
(e.g. heart-rate lines are tens of bpm apart); median error no worse than mean error. If coverage collapses during
movement, the 150-second line, the window length or the plausibility limits need revisiting — a code change in
`ingestion.py` with its own design note, never a silent edit.

## 3. Calibrate against a cuff (clinic)

### Recording a check

During a visit, with the band on her wrist and her phone uploading:

1. She sits, rested 5 minutes, back supported, arm at heart level.
2. Measure with the hospital's **validated upper-arm cuff** (ideally one on a validated-device list, for use in
   pregnancy). Note the exact time.
3. The clinician (provider, nurse or care manager) records it: web **Device Calibration → Create Calibration
   Check** (`POST /api/device-calibration-checks/`) with the band, the time, the cuff's make/model and its
   systolic/diastolic/pulse.
4. The server pairs it with the band's 5-minute window covering that time (band minus cuff is stored). If her phone
   has not uploaded yet the check says `no_window`: **Match Calibration Check** later.
5. A check taken wrongly is **voided** with a reason, never deleted.

Repeat on different women and visits. The band takes its own blood pressure at some point in the window; the
report shows how far apart the two measurements were (`bp_gap_seconds`). Aim to trigger the band's BP measurement
right after the cuff, so the gap stays small.

### Reading the report

- Hospital: **Get Calibration Report** (`/api/device-calibration-checks/report/?model=&firmware=`), its own checks.
- Platform admin: **Get Device Model Calibration Report**
  (`/api/platform-admin/device-models/{id}/calibration-report/?firmware=`), every hospital's, counts and statistics
  only.

Statistics are plain arithmetic (band minus cuff): bias, SD, Bland-Altman 95% limits (bias ± 1.96 SD), mean
absolute difference, % within 5/10/15 mmHg.

### What counts as passing

`screening_result: pass` means **ISO 81060-2:2018 criterion 1** holds for systolic **and** diastolic: mean
difference within ±5 mmHg and SD at most 8 mmHg, on at least **255 pairs from 85 different women** (the standard's
own minimum sample: 85 subjects × 3). Below that sample the answer is `insufficient_data`, never a pass.

This is a **screening**, not a formal validation. ISO 81060-2 also prescribes the population mix, two trained
observers using auscultation as the reference, the measurement sequence, criterion 2 (per-subject) and its own
requirements for pregnant women (including pre-eclampsia); a cuffless wearable is better judged against IEEE 1708
or ISO 81060-3. None of that is checked by the platform. Heart rate is reported but not judged (no criterion
adopted).

## 4. Putting a model on the approved list (platform admin)

Console: **Platform Admin — Device Models → Create Device Model Validation**
(`POST /api/platform-admin/device-models/{id}/validations/`), per **firmware version**:

- `evidence_kind: calibration_report` — the server recomputes the cross-hospital report for exactly that model and
  firmware and refuses unless it is `pass`; the report is frozen onto the validation.
- `evidence_kind: published_study` — a published validation of this model (on this firmware), cited in
  `evidence_reference` (authors, journal, year, DOI), with a `note` on why it applies (population, firmware).

Then: bands of that model on that firmware send verified readings; every other firmware stays
`unverified_device` (her app shows "This band's software version has not been validated"). A firmware update needs
its own validation. A recall or a failed re-check: **Revoke Device Model Validation** with a reason. Every grant and
revocation is in the platform audit log. `clinically_validated` cannot be typed in anywhere.

Before granting the first validation, agree in writing with the clinical lead which evidence is enough for which
use (display to her, the care team's dashboard, the safety net).
