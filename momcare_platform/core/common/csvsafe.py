"""CSV that a spreadsheet will not run (CSV/formula injection), for every file
the platform writes: report exports (Phase 12, where this began), the bulk
onboarding templates and reports, and the console's compliance exports
(Phase 23). Moved here so core and modules share one rule."""

from __future__ import annotations

import csv
import io

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value) -> str:
    """A CSV cell that a spreadsheet will not run as a formula (CSV
    injection): text starting with = + - @ (or a tab / carriage return) gets a
    leading apostrophe. A plain number (``-3.5``) is left alone."""
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_PREFIXES):
        try:
            float(text)
        except ValueError:
            return "'" + text
    return text


def csv_bytes(rows, *, bom: bool = True) -> bytes:
    """Rows (lists of cells) as UTF-8 CSV, every cell made safe; with a BOM so
    Excel opens UTF-8 names correctly."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for row in rows:
        writer.writerow([safe_cell(cell) for cell in row])
    return (("﻿" if bom else "") + buffer.getvalue()).encode("utf-8")
