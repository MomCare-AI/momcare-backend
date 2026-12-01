"""Upload checks for documents (Phase 6).

Every check works on the bytes, never on what the client says:

- **Type by magic bytes**: JPEG, PNG, WebP or PDF. The client's Content-Type
  and file extension are ignored -- an ``.exe`` renamed ``scan.jpg`` is refused,
  and an SVG/HTML upload (script on the API origin) can never get in.
- **Limits**: images up to 10 MB and 40 megapixels (a decompression bomb is
  refused before it is decoded); PDFs up to 10 pages (and 20 MB), counted with
  pypdfium2, which also refuses an encrypted or broken PDF.
- **EXIF stripped**: every image is decoded and re-encoded without metadata
  (GPS position, camera serial, original timestamps). The orientation tag is
  applied to the pixels first, so a phone photo is not stored sideways.

``check_upload`` returns the clean bytes to store, their sniffed MIME type, the
page count and the SHA-256 of what is stored.
"""

from __future__ import annotations

import hashlib
import io
import re
import unicodedata
from dataclasses import dataclass

from django.conf import settings

MIME_JPEG = "image/jpeg"
MIME_PNG = "image/png"
MIME_WEBP = "image/webp"
MIME_PDF = "application/pdf"
EXTENSIONS = {MIME_JPEG: "jpg", MIME_PNG: "png", MIME_WEBP: "webp", MIME_PDF: "pdf"}
MAX_IMAGE_PIXELS = 40_000_000


class UploadRejected(ValueError):
    """The file cannot be stored; the message is safe to show the user."""

    def __init__(self, message: str, code: str = "invalid_file"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CleanUpload:
    data: bytes
    mime_type: str
    page_count: int
    sha256: str
    filename: str

    @property
    def extension(self) -> str:
        return EXTENSIONS[self.mime_type]


def sniff_mime(head: bytes) -> str | None:
    if head.startswith(b"\xff\xd8\xff"):
        return MIME_JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return MIME_PNG
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return MIME_WEBP
    if head.startswith(b"%PDF-"):
        return MIME_PDF
    return None


def sanitize_filename(name: str | None, extension: str) -> str:
    """A display name safe to keep and to send back in Content-Disposition:
    no path, no control or quote characters, at most 100 characters, and the
    extension of the type actually detected."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = unicodedata.normalize("NFKC", base)
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = re.sub(r"[^\w\- ]+", "_", stem, flags=re.UNICODE).strip(" ._") or "document"
    return f"{stem[:90]}.{extension}"


def _strip_image(data: bytes, mime: str) -> bytes:
    from PIL import Image, ImageOps  # noqa: PLC0415

    try:
        with Image.open(io.BytesIO(data)) as probe:
            width, height = probe.size
            if width * height > MAX_IMAGE_PIXELS:
                raise UploadRejected("This image is too large (over 40 megapixels).", "image_too_large")
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            upright = ImageOps.exif_transpose(image)
            out = io.BytesIO()
            if mime == MIME_JPEG:
                if upright.mode not in ("RGB", "L"):
                    upright = upright.convert("RGB")
                # No exif=, no icc_profile=: Pillow writes no metadata unless asked.
                upright.save(out, format="JPEG", quality=90, optimize=True)
            elif mime == MIME_PNG:
                upright.save(out, format="PNG", optimize=True)
            else:
                upright.save(out, format="WEBP", quality=90)
            return out.getvalue()
    except UploadRejected:
        raise
    except Exception as exc:  # Pillow raises many types for a broken file
        raise UploadRejected("This image could not be read. Take the photo again.", "unreadable_image") from exc


def count_pdf_pages(data: bytes) -> int:
    import pypdfium2 as pdfium  # noqa: PLC0415

    try:
        pdf = pdfium.PdfDocument(data)
    except Exception as exc:  # pdfium raises PdfiumError for broken or encrypted files
        raise UploadRejected(
            "This PDF could not be opened (damaged or password-protected).", "unreadable_pdf"
        ) from exc
    try:
        return len(pdf)
    finally:
        pdf.close()


def check_upload(uploaded) -> CleanUpload:
    """Validate an uploaded file (Django ``UploadedFile``) and return what to store."""
    if uploaded is None:
        raise UploadRejected("Attach a file.", "file_required")
    pdf_limit = settings.MOMCARE_MEDIA_MAX_PDF_BYTES
    image_limit = settings.MOMCARE_MEDIA_MAX_IMAGE_BYTES
    if (getattr(uploaded, "size", 0) or 0) > max(pdf_limit, image_limit):
        raise UploadRejected("This file is too large.", "file_too_large")
    # Read one byte past the largest limit, never the whole of an oversized upload.
    data = uploaded.read(max(pdf_limit, image_limit) + 1)
    if not data:
        raise UploadRejected("The file is empty.", "empty_file")
    mime = sniff_mime(data[:16])
    if mime is None:
        raise UploadRejected("Only JPEG, PNG, WebP photos or PDF files can be uploaded.", "unsupported_type")

    if mime == MIME_PDF:
        if len(data) > pdf_limit:
            raise UploadRejected(f"PDFs can be at most {pdf_limit // (1024 * 1024)} MB.", "file_too_large")
        pages = count_pdf_pages(data)
        max_pages = settings.MOMCARE_MEDIA_MAX_PDF_PAGES
        if pages < 1:
            raise UploadRejected("This PDF has no pages.", "unreadable_pdf")
        if pages > max_pages:
            raise UploadRejected(f"PDFs can have at most {max_pages} pages; this one has {pages}.", "too_many_pages")
        clean, page_count = data, pages
    else:
        if len(data) > image_limit:
            raise UploadRejected(f"Photos can be at most {image_limit // (1024 * 1024)} MB.", "file_too_large")
        clean, page_count = _strip_image(data, mime), 1

    return CleanUpload(
        data=clean,
        mime_type=mime,
        page_count=page_count,
        sha256=hashlib.sha256(clean).hexdigest(),
        filename=sanitize_filename(getattr(uploaded, "name", ""), EXTENSIONS[mime]),
    )
