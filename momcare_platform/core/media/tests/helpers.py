"""Files for the document tests, made with Pillow (no binary fixtures)."""

from __future__ import annotations

import io
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageDraw, ImageFilter, ImageFont

_FONT = Path(__file__).resolve().parents[2] / "common" / "fonts" / "DejaVuSans.ttf"


def png_bytes(size=(120, 80), text="Hb 10.2") -> bytes:
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((5, 5), text, fill="black")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def report_photo_bytes(*, blur: float = 0.0, brightness: float = 1.0, size=(900, 1200), fmt="PNG") -> bytes:
    """A readable photo of a printed report (clear enough for the upload photo
    check in ``core/media/quality.py``); ``blur``/``brightness`` spoil it."""
    image = Image.new("RGB", size, (245, 243, 238))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(_FONT), max(12, size[0] // 45))
    y = size[1] // 12
    for line in (
        "City Diagnostic Lab",
        "Patient Name: Ayesha Khan    Age: 28",
        "Sample Collected: 20/11/2026",
        "Test            Result   Unit     Reference",
        "Haemoglobin     10.2     g/dL     11.5 - 15.5",
        "Blood Glucose   94       mg/dL    70 - 100",
        "Serum Ferritin  18       ng/mL    15 - 150",
    ) * 2:
        draw.text((size[0] // 14, y), line, fill=(20, 20, 20), font=font)
        y += size[1] // 24
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    if brightness != 1.0:
        image = Image.eval(image, lambda v: int(v * brightness))
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


def jpeg_with_exif(size=(120, 80)) -> bytes:
    """A JPEG carrying GPS-ish EXIF and an orientation tag, as a phone writes."""
    image = Image.new("RGB", size, "white")
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"  # Make
    exif[0x0110] = "Model X"  # Model
    exif[0x0112] = 6  # Orientation: rotate 90 CW to display
    exif[0x9003] = "2026:11:20 09:15:00"  # DateTimeOriginal
    out = io.BytesIO()
    image.save(out, format="JPEG", exif=exif.tobytes())
    return out.getvalue()


def webp_bytes() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(out, format="WEBP")
    return out.getvalue()


def pdf_bytes(pages: int = 1) -> bytes:
    images = [Image.new("RGB", (200, 280), "white") for _ in range(pages)]
    out = io.BytesIO()
    images[0].save(out, format="PDF", save_all=True, append_images=images[1:])
    return out.getvalue()


def upload(data: bytes, name: str = "report.png", content_type: str = "image/png") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, data, content_type=content_type)
