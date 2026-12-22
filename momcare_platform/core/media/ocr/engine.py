"""The OCR engine behind one small interface (Phase 6, decision D8).

``EasyOCREngine`` is the real one: EasyOCR on CPU, in the OCR worker process
(queue ``ocr``). easyocr and torch are an optional dependency group (``uv sync
--group ocr``), so they are imported lazily, only here, and only when a job
runs -- the web process and CI never install them.

``FakeOCREngine`` is a deterministic stand-in for tests and development: it
"reads" ``settings.MOMCARE_FAKE_OCR_TEXT`` (one line per row) or a built-in
sample for the purpose. Its output says ``engine="fake"`` on every extraction,
so a fake result can never pass for a real reading.

Languages: English only by default. The spike (Phase 6 design doc) measured
that adding Urdu (``['ur', 'en']``) *degraded* English text (DOB misread,
"/" lost in units), and every target field here is Latin script or digits even
on a Pakistani CNIC, so Urdu is not switched on.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass, field
from typing import Protocol

from django.conf import settings

logger = logging.getLogger(__name__)


@dataclass
class OCRLine:
    """One text segment the engine found. ``box`` is [x0, y0, x1, y1] in
    pixels of the page image (for the UI to highlight)."""

    text: str
    confidence: float
    page: int = 1
    box: list[float] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


class EngineUnavailable(RuntimeError):
    """The configured engine cannot run in this process (not installed)."""


class OCREngine(Protocol):
    name: str
    languages: tuple[str, ...]

    def read(self, pages: list, *, hint: str) -> list[OCRLine]: ...


def lines_from_text(text: str, *, confidence: float = 0.9, page: int = 1) -> list[OCRLine]:
    """Turn plain text into OCR lines, one row per line, with made-up boxes
    24 px tall. ``|`` splits a row into cells (the way EasyOCR returns table
    columns), placed on a fixed 320 px column grid so a table's columns line
    up from row to row as they do on paper."""
    out: list[OCRLine] = []
    for row, raw in enumerate(text.strip("\n").splitlines()):
        y = 20 + row * 40
        for column, segment in enumerate(raw.split("|")):
            seg = segment.strip()
            if not seg:
                continue
            x = 20.0 + column * 320
            width = min(14.0 * len(seg), 300.0)
            out.append(OCRLine(text=seg, confidence=confidence, page=page, box=[x, y, x + width, y + 24]))
    return out


class FakeOCREngine:
    name: str = "fake"
    languages: tuple[str, ...] = ("en",)

    def read(self, pages: list, *, hint: str) -> list[OCRLine]:
        from momcare_platform.core.media.ocr import samples  # noqa: PLC0415

        text = getattr(settings, "MOMCARE_FAKE_OCR_TEXT", None)
        if text is None:
            text = samples.SAMPLES.get(hint, "")
        return lines_from_text(text)


class EasyOCREngine:
    name: str = "easyocr"
    languages: tuple[str, ...] = ("en",)

    _reader = None
    _lock = threading.Lock()

    @classmethod
    def _get_reader(cls):
        """One Reader per process, built on first use and kept warm: building
        it costs 2-6 s and ~1.3 GB (spike), so a worker must never rebuild it
        per job."""
        if cls._reader is None:
            with cls._lock:
                if cls._reader is None:
                    try:
                        import easyocr  # noqa: PLC0415
                    except ImportError as exc:
                        raise EngineUnavailable(
                            "EasyOCR is not installed in this process (install the `ocr` dependency group)."
                        ) from exc
                    kwargs = {
                        "gpu": False,
                        "download_enabled": bool(settings.MOMCARE_OCR_DOWNLOAD_MODELS),
                        "verbose": False,
                    }
                    if settings.MOMCARE_OCR_MODEL_DIR:
                        kwargs["model_storage_directory"] = settings.MOMCARE_OCR_MODEL_DIR
                    try:
                        cls._reader = easyocr.Reader(list(cls.languages), **kwargs)
                    except FileNotFoundError as exc:
                        raise EngineUnavailable("The EasyOCR model files are missing on this worker.") from exc
        return cls._reader

    def read(self, pages: list, *, hint: str) -> list[OCRLine]:
        import numpy as np  # noqa: PLC0415

        reader = self._get_reader()
        out: list[OCRLine] = []
        for number, image in enumerate(pages, start=1):
            results = reader.readtext(np.asarray(image.convert("RGB")))
            for bbox, text, conf in results:
                xs = [float(p[0]) for p in bbox]
                ys = [float(p[1]) for p in bbox]
                out.append(
                    OCRLine(
                        text=str(text),
                        confidence=float(conf),
                        page=number,
                        box=[min(xs), min(ys), max(xs), max(ys)],
                    )
                )
            if number == 1 and len(pages) > 1 and not_a_lab_report(hint, out):
                # Each page takes seconds to read on this CPU worker: a
                # document whose first page shows no test is not read on.
                break
        return out


def not_a_lab_report(hint: str, lines: list[OCRLine]) -> bool:
    """A lab report whose first page was read and shows nothing a lab report
    prints. Other purposes (ID cards and the like) are always read in full."""
    if hint != "lab_report" or not lines:
        return False
    from momcare_platform.core.media.ocr.parsers import looks_like_lab_report  # noqa: PLC0415

    return not looks_like_lab_report([line.text for line in lines])


def get_engine() -> OCREngine:
    name = settings.MOMCARE_OCR_ENGINE
    if name == "fake":
        return FakeOCREngine()
    if name == "easyocr":
        return EasyOCREngine()
    raise EngineUnavailable(f"Unknown OCR engine {name!r} (DJANGO_MOMCARE_OCR_ENGINE).")
