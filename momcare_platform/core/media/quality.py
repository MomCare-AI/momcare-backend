"""Is this photo of a report clear enough to read? (10 Dec 2026)

Run on a lab report photo at upload, before anything is stored, so the person
holding the phone is told at once to take it again -- instead of a review
opening that a clinician can only reject. Only clearly unusable photos are
refused: anything borderline is stored and left to OCR, whose own outcome
(``labs.checks``) asks for a new photo if nothing could be read.

Four plain measurements on a grey, box-averaged copy about 640 px on its long
side (averaging cancels camera noise, which otherwise reads as detail):

- **too small**: the shorter side under ``MIN_SIDE_PX`` (a thumbnail, or a
  forwarded preview);
- **too dark**: mean brightness under ``MIN_MEAN_BRIGHTNESS`` of 255;
- **blank**: almost no difference between dark and light (the 1st to 99th
  percentile spread under ``MIN_SPREAD``) -- a white page, the inside of a
  pocket, or glare over the whole sheet;
- **blurry**: the sharpest edges (99.5th percentile of the absolute Laplacian),
  divided by the photo's own contrast so a dim photo is not called blurry,
  under ``MIN_SHARPNESS``.

Calibrated on synthetic report pages (four page sizes, two font sizes, with and
without camera-like noise; `docs/design/2026-12-10-lab-report-checks.md`): a
sharp page scores 97-114, a slightly blurred one (Gaussian radius 0.1% of the
width) 55-83, radius 0.2% 28-47; heavy blur (0.4% and up) mostly 9-23. The
limit of 20 leaves a fivefold margin under any sharp page. **Not yet measured
on real phone photos** -- the thresholds are settings so they can be tuned.

PDFs are not checked here (a digital PDF is sharp; a scanned one goes to OCR).
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
from django.conf import settings
from PIL import Image, ImageFilter

from momcare_platform.core.media.validation import MIME_PDF, UploadRejected

WORKING_LONG_SIDE = 640

MESSAGES = {
    "photo_too_small": (
        "This photo is too small to read. Take a new photo of the whole report, close enough to fill the screen."
    ),
    "photo_too_dark": "This photo is too dark to read. Take it again in good light.",
    "photo_blank": (
        "We could not see a report in this photo. Take a photo of the printed page, flat and without glare."
    ),
    "photo_blurry": (
        "This photo is blurry. Hold the phone still, tap the screen to focus on the report and take it again."
    ),
}


@dataclass(frozen=True)
class PhotoMeasures:
    width: int
    height: int
    mean_brightness: float
    spread: float
    sharpness: float


def measure(data: bytes) -> PhotoMeasures:
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        width, height = image.size
        grey = image.convert("L")
    factor = max(1, round(max(width, height) / WORKING_LONG_SIDE))
    small = grey.reduce(factor).filter(ImageFilter.GaussianBlur(0.8))
    a = np.asarray(small, dtype=np.float32)
    spread = float(np.percentile(a, 99) - np.percentile(a, 1))
    if a.shape[0] < 3 or a.shape[1] < 3:
        sharpness = 0.0
    else:
        lap = np.abs(a[1:-1, 1:-1] * 4 - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:])
        sharpness = 100 * float(np.percentile(lap, 99.5)) / max(spread, 1.0)
    return PhotoMeasures(width, height, float(a.mean()), spread, sharpness)


def problem(measures: PhotoMeasures) -> str | None:
    """The first reason this photo cannot be read, as a code, or None."""
    if min(measures.width, measures.height) < settings.MOMCARE_REPORT_PHOTO_MIN_SIDE_PX:
        return "photo_too_small"
    if measures.mean_brightness < settings.MOMCARE_REPORT_PHOTO_MIN_BRIGHTNESS:
        return "photo_too_dark"
    if measures.spread < settings.MOMCARE_REPORT_PHOTO_MIN_SPREAD:
        return "photo_blank"
    if measures.sharpness < settings.MOMCARE_REPORT_PHOTO_MIN_SHARPNESS:
        return "photo_blurry"
    return None


def check_report_photo(data: bytes, mime_type: str) -> None:
    """Raise ``UploadRejected`` (a 400 the person can act on) for a photo that
    cannot be read. PDFs pass untouched."""
    if mime_type == MIME_PDF:
        return
    try:
        measures = measure(data)
    except Exception:  # check_upload already opened it; never block on our own measuring
        return
    code = problem(measures)
    if code is not None:
        raise UploadRejected(MESSAGES[code], code)
