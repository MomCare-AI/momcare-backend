# Phase 15: Real health-band integration (backend side)

**Date:** 2026-12-02 · **Status:** In review · **Branch:** `feat/phase-15-band-integration` (stacked on Phase 14)
**Roadmap section:** `2026-12-01-backend-roadmap-design.md` → "Phase 15". Plan: this document.
Runbook for the team with the hardware: `docs/band-hardware-runbook.md`.

## Goal and honest scope

The roadmap's Phase 15 is: connect the real band through the Flutter app, calibrate it against a cuff, measure the
5-minute window rule on real recordings (the paper says it was never tested on band data), report firmware/version,
and fill the approved-model list with tested devices. It depends on hardware, and **no band, recording or cuff was
available in this environment; none was faked**. This phase therefore builds everything the backend needs so that,
the moment a band exists, the remaining work is collecting data — not changing code:

1. firmware / hardware / app version reporting, history, and verification per firmware;
2. cuff calibration checks, matched to the band's own windows, with a plain agreement report;
3. a replay tool that measures the window rule on a raw per-second recording through the server's own functions;
4. an evidence-gated approved-model list (no model is validated by this phase);
5. a runbook for the team.

Nothing here has been run against a real band. Every number below about agreement or coverage comes from synthetic
or simulator data and says nothing about any device.

## What was built

### 1. Version reporting (`vitals/devices.py::record_versions`, `vitals/ingestion.py::parse_device_info`)
- Her app sends `firmware`, `hardware_version`, `app_version` (all optional) on `POST /api/my-device/pair/`,
  `POST /api/my-device/status/`, and as a top-level `device` object on `POST /api/my-device/windows/`. Shared rule
  `version` in `core/common/validators.py` (1-64 ASCII letters/digits, inside also `space . _ + ( ) -`), served by
  `GET /api/meta/validation-rules/`.
- Stored on `Device` (`firmware` existed; + `hardware_version`, `app_version`, `versions_reported_at`). Only keys
  sent change; a real change writes one `DeviceEvent(version_changed, detail={from, to, verified})`, so the band's
  firmware history is on record (hospital device detail shows it in `recent_events`).
- On an upload the versions are recorded **before** the windows, and every reading stores `device_firmware`.
- `Device.unverified_reason` = `no_model` / `model_retired` / `model_not_validated` / `firmware_not_validated` / null;
  `is_verified` is `unverified_reason is None`. Her `GET /api/my-device/` `warning` says "software version" for the
  firmware case. Upload responses add `unverified_reason` and `firmware`.

### 2. Cuff calibration (`vitals/calibration.py`, `api/calibration_views.py`)
- `DeviceCalibrationCheck` (`monitoring_devicecalibrationcheck`, RLS on `organization_id`, `monitoring/0027`): the
  cuff's systolic/diastolic/pulse, its make/model and method (automated cuff / auscultation), the time; the band's
  window values (median HR, last valid BP in the window and when it was measured), `bp_gap_seconds`, differences
  **band minus cuff**, the model and firmware at that time, whose wrist (patient, pregnancy), who recorded it.
- Matching: the band's non-empty window with `window_start ≤ measured_at < window_end`, among the caller's
  hospital's readings. No window yet → kept as `no_window` (only if the band is on one of the hospital's
  pregnancies now, so the check still names whose wrist it was); `POST …/match/` retries against the same woman's
  windows.
- Never edited; `POST …/void/` (reason) removes it from every report.
- Report (`GET /api/device-calibration-checks/report/?model=&firmware=&device=`, the hospital's own checks; and
  `GET /api/platform-admin/device-models/{id}/calibration-report/?firmware=`, every hospital, statistics and counts
  only): n, bias, SD, Bland-Altman 95% limits of agreement, mean absolute difference, % within 5/10/15 mmHg for
  systolic, diastolic and heart rate; ISO 81060-2:2018 criterion 1 for systolic and diastolic; `screening_result`
  pass / fail / insufficient_data. Every response carries the statement that this is screening, not validation.

### 3. Window-rule replay (`vitals/window_replay.py`, `manage.py replay_band_recording`)
- Input: CSV (header) or JSON rows with `timestamp` (ISO 8601 with zone, or epoch seconds), `heart_rate`, `spo2`,
  `temperature` (°C), `respiratory_rate`, optional `ref_<vital>` reference columns.
- Splits into 300-second windows (on 5-minute clock boundaries, or from the first second), builds the same
  `ParsedWindow` the upload path builds and calls `ingestion.window_value` / `ingestion.summarise_window` — the
  production code, not a copy.
- Reports per vital: windows, windows passing (≥ 150 usable), coverage %, usable seconds (min/p10/median/max),
  implausible samples, a threshold sweep (100/150/200/250), and with a reference the agreement of the window
  **median** and of the window **mean** with the reference's own window median. Edge windows not fully covered by
  the file are excluded and counted. Duplicate seconds, unreadable values and ignored columns are reported.
- `--write-simulated PATH` writes a recording from the Phase 5 simulator to try the tool; labelled synthetic.

### 4. Approved-model list (`vitals/approvals.py`)
- `DeviceModelValidation` (`monitoring_devicemodelvalidation`, platform reference data, no RLS): model, exact
  `firmware_version`, `evidence_kind`, `evidence_reference`, `evidence_summary` (frozen report), `vitals_covered`,
  note, who/when; revoked (who/when/why), never edited. One active validation per model + firmware (partial unique).
- `POST /api/platform-admin/device-models/{id}/validations/`: `calibration_report` → the server computes the
  cross-hospital report for that model + firmware and refuses (409 `evidence_not_passing`, with the report) unless it
  is `pass`; `published_study` → citation (≥ 20 chars) and note (≥ 20) required. `GET …/validations/`,
  `POST …/validations/{vid}/revoke/` (reason). Grant/revoke and every catalogue create/update/delete write
  `PlatformAuditLog` (`target_type: device_model`).
- `DeviceModel.clinically_validated` and the new `validated_firmware` follow the active validations and are **never
  input**: the console answers 400 if `clinically_validated` is sent; Django admin shows both read-only and the new
  tables read-only.

### 5. Runbook — `docs/band-hardware-runbook.md`
What to record (raw per-second stream plus time-synchronised references; cuff checks in clinic), the file format, how
to run the replay and read the calibration report, what counts as passing, and how a model goes on the list.

## Data model

| Table | Change |
|---|---|
| `monitoring_device` | + `hardware_version`, `app_version`, `versions_reported_at` |
| `monitoring_devicemodel` | + `validated_firmware` (JSON list, derived) |
| `monitoring_deviceevent` | new type `version_changed` |
| `monitoring_vitalreading` | + `device_firmware` (`varchar NOT NULL DEFAULT ''`: constant default, no table rewrite on PG ≥ 11) |
| `monitoring_devicemodelvalidation` | new; no RLS (platform reference data, aggregates only) |
| `monitoring_devicecalibrationcheck` | new; RLS on `organization_id` (`monitoring/0027`); `KEPT_WITH_SENDER` on transfer |
| `platform_admin_platformauditlog` | target type `device_model` (choices only) |

## Endpoints

| Method | Path | Who |
|---|---|---|
| POST | `/api/my-device/pair/`, `/status/`, `/windows/` | her app (new optional version fields) |
| GET/POST | `/api/device-calibration-checks/` | read: clinicians + hospital_admin; write: clinicians |
| GET | `/api/device-calibration-checks/{id}/`, `/report/` | clinicians + hospital_admin |
| POST | `/api/device-calibration-checks/{id}/match/`, `/void/` | clinicians |
| GET | `/api/platform-admin/device-models/{id}/calibration-report/` | platform admin |
| GET/POST | `/api/platform-admin/device-models/{id}/validations/` | platform admin |
| POST | `/api/platform-admin/device-models/{id}/validations/{vid}/revoke/` | platform admin |

Postman: web `Device Calibration` (new), `Platform Admin — Device Models` (+4, Create/Update bodies no longer send
`clinically_validated`), `Devices → Get Device` description; mobile `My Device` (version fields on Pair, Send Status,
Upload Windows).

## Builder's calls

1. **Firmware validation is by exact version string, not a range.** Evidence is about the version that was tested;
   a range would vouch for versions nobody measured. The app must send the SDK's string unchanged.
2. **A pre-Phase-15 catalogue entry marked validated (empty `validated_firmware`) keeps vouching for any firmware**
   until an admin revokes it. Silently un-validating live data on deploy would change readings' flags without anyone
   deciding it; DEPLOY.md asks for a one-time look at the list. New validations always name a firmware.
3. **Versions on the batch, not per window.** The phone reports what the band says at upload; a buffer spanning a
   firmware update is attributed to the new version (runbook: upload the old buffer first). Per-window firmware waits
   for a vendor SDK that exposes it.
4. **Unknown top-level keys in a window batch are now refused (400)**, like unknown keys inside a window already
   were: a typo in `device` must not silently drop the version report.
5. **Version history in `DeviceEvent`** (new type) rather than a new table: it is already the band's append-only,
   tenant-scoped history with the right owner logic (NGO bands included).
6. **App version recorded with the band's versions.** It changes more often, but a calibration or a coverage drop can
   follow an app update as easily as a firmware one.
7. **The pass/fail criterion is ISO 81060-2:2018 criterion 1 only**, for systolic and diastolic separately; both must
   hold for `pass`. Criterion 2 (per-subject; a table of SD limits by mean difference) is not encoded — I did not want
   to transcribe that table without the standard's text in front of me; it is reported as not judged.
8. **Minimum sample: 255 BP pairs from at least 85 women** — the standard's own sample (85 subjects × 3 paired
   determinations). Below it: `insufficient_data`, neither pass nor fail. Statistics are still shown for any n
   (SD/limits need n ≥ 2; never a 0 that reads as perfect).
9. **Heart rate is reported, not judged.** No criterion for a wrist band's pulse against a cuff's pulse reading has
   been adopted; picking one is a clinical-engineering decision.
10. **Matching = the one window covering the cuff time**, end exclusive. The band's BP is a spot value somewhere in
    that window; the gap is stored and summarised (median/max) instead of filtered by a number I would have to invent.
11. **Clinicians record and void; the hospital admin reads only** (it oversees, it does not take measurements — the
    same line as `IsClinician`). Hospital-wide, not location-scoped: device quality is hospital inventory, like the
    Phase 5 device endpoints.
12. **Copies, not joins.** Band values, model and firmware are copied onto the check; `band_reading` has no database
    FK constraint (inbound FKs block partitioning the readings table, Phase 13). After a transfer the check stays
    with the measuring hospital (`KEPT_WITH_SENDER`), readable without her moved readings; serializers read related
    rows through `related_or_none`, list views prefetch.
13. **A no-window check needs a current wearer at this hospital**, so a check can never be created against a band
    with no woman attached; re-matching only looks at that woman's windows.
14. **Two kinds of evidence.** The platform's own passing calibration report, or a published validation study
    (citation + why it applies). Many wearables have published ISO/IEEE validations; refusing them would force the
    team to re-run a full study. The bar for a study is a citation and a written justification, audited.
15. **Validation covers the band, not single vitals.** `vitals_covered` is recorded for the reader, but
    `unverified_device` stays one flag per reading, as in Phase 5. Per-vital verification is deferred.
16. **The platform report pools all firmware when none is given**, and says so (`firmware_pooled`); a validation is
    always computed for one firmware.
17. **Replay windows align to 5-minute clock boundaries by default** (`--align first` available). Phase 5 does not
    require alignment, so both are offered; edge windows are excluded rather than counted as dropouts.
18. **Replay error is window median vs the reference's own window median** (same ≥ 150 rule on the reference), and
    the mean is measured beside it — the paper's argument for the median, tested on real seconds once they exist.
19. **Duplicate seconds keep the first sample** (counted), as a per-second SDK feed would.
20. **Catalogue changes are now audited** (create/update/delete), which Phase 5 had not done — Phase 9's rule.

## Deferred / not built in this phase (needs the hardware or a decision)

- **Connecting a real band or smartwatch through the Flutter app** (the app team, with the device and its SDK).
- **The window-rule measurement on real recordings**: not done. The tool is tested on synthetic and simulator data
  only; no coverage or error figure for any band exists.
- **Cuff calibration on real women**: not done; no check exists. No pass, no fail.
- **The approved-model list stays empty**: no model was validated by this phase.
- **Skin vs core temperature** (from Phase 5): a clinical decision is still needed before band temperature feeds the
  safety net (convert with a validated vendor algorithm, or exclude it).
- **Vendor raw → 0-10 mapping for stress and activity** (from Phase 5): needs the vendor's documentation.
- **ISO 81060-2 criterion 2**, the standard's population/observer/sequence requirements and its pregnancy-specific
  requirements; **IEEE 1708 / ISO 81060-3** grading for cuffless devices (more apt for a wrist band): to adopt with a
  clinical engineer and the standards' texts.
- **A heart-rate (pulse) accuracy criterion**, and calibration of SpO2 / respiratory rate / temperature against
  references (the replay compares them per second when a reference column exists; there is no clinic workflow).
- **Per-vital verification** (e.g. HR validated, BP not) and **per-window firmware**.
- **A pass line for the window rule**: none pre-agreed; the runbook gives a starting point for the clinical lead.
- Web UI for the new endpoints (frontend repository).

## Clinical and standards sources

- ISO 81060-2:2018, *Non-invasive sphygmomanometers — Part 2: Clinical investigation of intermittent automated
  measurement type*: criterion 1 (mean difference within ±5 mmHg, SD ≤ 8 mmHg) and the minimum sample of 85
  subjects with 3 paired determinations each (255). Used as a screening line only; the platform does not perform the
  standard's protocol.
- Bland JM, Altman DG. Statistical methods for assessing agreement between two methods of clinical measurement.
  *Lancet* 1986;327(8476):307-310 — limits of agreement = bias ± 1.96 SD of the differences.
- % within 5/10/15 mmHg are the bands the British Hypertension Society protocol counts; reported without a grade.
- Plausibility limits are the existing `VITAL_LIMITS`; the window rule (300 s, ≥ 150 usable, median) is the
  roadmap's / paper's, unchanged.
- **Not reviewed by an obstetrician or a clinical engineer**, including the choice of criterion and minimum sample.

## Verification

- Tests added (58): `vitals/tests/test_phase15_window_replay.py` (22, no database: agreement statistics, criterion 1
  boundaries and the minimum sample, the paper's example measured (median error 0 vs mean 8.5 bpm), 149 vs 150,
  implausible seconds, edge windows and alignment, °C comparison, epoch/JSON/duplicates/unreadable values, refused
  files, the command end to end on a simulator recording), `tests/api/test_phase15_firmware.py` (17),
  `tests/api/test_phase15_calibration.py` (20, including a pass on 255 pairs / 85 women, a fail with SD 12 on another
  firmware, the cross-hospital report holding no patient or hospital id), `tests/api/test_phase15_approvals.py` (9).
  One Phase 5 test changed on purpose: the catalogue no longer accepts `clinically_validated`.
- **Fault injection** (protection removed → named test failed → restored), all 13 failed as they should: check
  scoping to the hospital; band lookup through `hospital_devices` on record; clinician-only write; the minimum sample;
  voided checks excluded from the report; `clinically_validated` refused as input; calibration evidence must pass;
  a study must be cited; firmware in `is_verified`; unknown `device` keys refused; the `version` input rule; the
  console's platform-admin permission on the cross-hospital report; the `version_changed` history event. Not
  separately injectable: the hospital filter on `readings()` when matching (the band lookup before it already limits
  the band to the hospital; defence in depth with RLS).
- `scripts/verify_rls.py`: `monitoring_devicecalibrationcheck` fails closed and scopes to one hospital;
  `monitoring_devicemodelvalidation` has no RLS by design — all checks OK.
- `RESTRICTED=1 scripts/api_check/full_local.sh --show-errors` (server as a NOBYPASSRLS role): **470 ok**; the only
  ERRs are the three known AI-without-key 503s; every new or changed request is 2xx (Device Calibration 6/6, Platform
  Admin — Device Models 9/9, My Device with version fields). Afterwards, in that database: the folder's check is
  `matched` (diff_systolic 4.00) and voided, no validation is active, the main band reports firmware 2.4.1 / rev C.
  The remaining 4xx are the README's known ones. This run is the "exercise the endpoints against `runserver`" check.
- `replay_band_recording --write-simulated` then the replay on that file: 12 full windows, 6 passing per vital for
  the simulator's dropout scenario (synthetic data).
- Final checks (all green): `uv run pytest -q --create-db` → **2886 passed, 5 skipped**; `ruff check .` clean;
  `ruff format` clean on changed files; `mypy momcare_platform` no issues; `lint-imports` 2 kept, 0 broken;
  `makemigrations --check` no changes; `spectacular --validate --fail-on-warn` clean; `scripts/verify_rls.py` all OK.
