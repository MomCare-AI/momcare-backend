"""PDF rendering for every MomCare file (Phase 16, design X8).

ReportLab (a main dependency since Phase 12). Moved here from
``reports/exports.py`` so core apps can use it too (antenatal card and
discharge summary in Phase 18, invoices in Phase 23).

**Fonts.** An embedded Unicode TrueType font, DejaVu Sans (regular and bold,
``fonts/``, Bitstream Vera licence with DejaVu's public-domain changes --
``fonts/LICENSE-DejaVu.txt``), instead of ReportLab's built-in Helvetica,
which covers Latin-1 only: names in any Latin-extended script now render
instead of turning into black boxes. **Urdu (Arabic script) is not shaped**:
ReportLab does not join or reorder Arabic letters out of the box and no
shaper is a main dependency; PDFs stay English until the Phase 18 spike
reports on Noto Naskh Arabic plus shaping.

Every string goes through ``escape`` before it reaches a Paragraph:
Paragraph reads markup, and names are user text.
"""

from __future__ import annotations

import io
import threading
from pathlib import Path
from xml.sax.saxutils import escape

FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONT = "MomCareSans"
FONT_BOLD = "MomCareSans-Bold"
_registered = threading.Lock()
_done = False


def register_fonts() -> None:
    """Register the embedded fonts with ReportLab once per process."""
    global _done  # noqa: PLW0603 - a process-wide one-time registration
    if _done:
        return
    with _registered:
        if _done:
            return
        from reportlab.lib.fonts import addMapping  # noqa: PLC0415
        from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
        from reportlab.pdfbase.ttfonts import TTFont  # noqa: PLC0415

        pdfmetrics.registerFont(TTFont(FONT, str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont(FONT_BOLD, str(FONT_DIR / "DejaVuSans-Bold.ttf")))
        addMapping(FONT, 0, 0, FONT)
        addMapping(FONT, 1, 0, FONT_BOLD)
        addMapping(FONT, 0, 1, FONT)
        addMapping(FONT, 1, 1, FONT_BOLD)
        _done = True


def styles():
    """ReportLab's sample styles, switched to the embedded font."""
    from reportlab.lib.styles import getSampleStyleSheet  # noqa: PLC0415

    register_fonts()
    sheet = getSampleStyleSheet()
    for name in sheet.byName:
        style = sheet[name]
        bold = "Bold" in getattr(style, "fontName", "")
        style.fontName = FONT_BOLD if bold else FONT
    return sheet


def render_pdf(title: str, lines: list[str], tables, *, landscape_page: bool = False) -> bytes:
    """A titled document: ``lines`` of text, then each ``(header, rows)``
    table. The Phase 12 report layout, unchanged but for the font."""
    from reportlab.lib import colors  # noqa: PLC0415
    from reportlab.lib.pagesizes import A4, landscape  # noqa: PLC0415
    from reportlab.lib.units import mm  # noqa: PLC0415
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle  # noqa: PLC0415

    sheet = styles()
    cell_style = sheet["BodyText"].clone("cell", fontSize=7, leading=8.5)
    head_style = cell_style.clone("head", fontName=FONT_BOLD)
    buffer = io.BytesIO()
    pagesize = landscape(A4) if landscape_page else A4
    doc = SimpleDocTemplate(
        buffer,
        pagesize=pagesize,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title=title,
        author="MomCare",
    )
    story = [Paragraph(escape(title), sheet["Title"])]
    story += [Paragraph(escape(line), sheet["BodyText"]) for line in lines]
    width = pagesize[0] - 24 * mm
    for header, rows in tables:
        story.append(Spacer(1, 4 * mm))
        data = [[Paragraph(escape(str(c)), head_style) for c in header]]
        data += [[Paragraph(escape(str(c)), cell_style) for c in row] for row in rows]
        table = LongTable(data, colWidths=[width / len(header)] * len(header), repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecf7")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.append(table)
    doc.build(story)
    return buffer.getvalue()
