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
# Phase 20: audio for platform content (the weekly content's Urdu recording),
# accepted ONLY by the console's content upload (``check_audio_upload``):
# ``check_upload`` -- every document, photo and lab report -- never sniffs audio.
MIME_MP3 = "audio/mpeg"
MIME_M4A = "audio/mp4"
MIME_OGG = "audio/ogg"
AUDIO_MIMES = (MIME_MP3, MIME_M4A, MIME_OGG)
EXTENSIONS = {
    MIME_JPEG: "jpg",
    MIME_PNG: "png",
    MIME_WEBP: "webp",
    MIME_PDF: "pdf",
    MIME_MP3: "mp3",
    MIME_M4A: "m4a",
    MIME_OGG: "ogg",
}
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


# ── Audio (Phase 20, console upload only) ─────────────────────────────────────
# Brands of an MPEG-4 audio file (ISO/IEC 14496-12 ``ftyp``): an M4A/M4B, or the
# generic ``mp42``/``isom`` brands encoders write for AAC audio.
_M4A_BRANDS = frozenset({b"M4A ", b"M4B ", b"mp42", b"isom"})


def _mpeg_audio_frame(data: bytes, offset: int) -> bool:
    """An MPEG-1/2/2.5 Layer III frame header at ``offset``: 11 sync bits, a
    real version, layer III, a bitrate index that is neither "free" nor
    "bad", and a real sample rate."""
    if len(data) < offset + 4 or data[offset] != 0xFF or (data[offset + 1] & 0xE0) != 0xE0:
        return False
    version = (data[offset + 1] >> 3) & 0b11
    layer = (data[offset + 1] >> 1) & 0b11
    bitrate = (data[offset + 2] >> 4) & 0b1111
    sample_rate = (data[offset + 2] >> 2) & 0b11
    return version != 0b01 and layer == 0b01 and bitrate not in (0, 15) and sample_rate != 0b11


def sniff_audio(data: bytes) -> str | None:
    """MP3 (an ID3v2 tag then a frame, or a frame at once), M4A (``ftyp`` with an
    audio brand) or Ogg (``OggS`` carrying an Opus or Vorbis stream); else None."""
    if data[:3] == b"ID3" and len(data) >= 10:
        size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        offset = 10 + size + (10 if data[5] & 0x10 else 0)
        # Some encoders pad the tag with zero bytes before the first frame.
        limit = min(len(data), offset + 4096)
        while offset < limit and data[offset] == 0:
            offset += 1
        return MIME_MP3 if _mpeg_audio_frame(data, offset) else None
    if _mpeg_audio_frame(data, 0):
        return MIME_MP3
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in _M4A_BRANDS:
        return MIME_M4A
    if data[:4] == b"OggS" and len(data) >= 28 and data[4] == 0:
        first_page = data[:300]
        if b"OpusHead" in first_page or b"\x01vorbis" in first_page:
            return MIME_OGG
    return None


def check_audio_upload(uploaded) -> CleanUpload:
    """Validate an audio file for platform content: type by its bytes (the
    client's Content-Type and name are ignored), at most
    ``MOMCARE_CONTENT_AUDIO_MAX_BYTES``. Stored unchanged (no metadata in
    these files is personal: they are platform recordings)."""
    if uploaded is None:
        raise UploadRejected("Attach a file.", "file_required")
    limit = settings.MOMCARE_CONTENT_AUDIO_MAX_BYTES
    if (getattr(uploaded, "size", 0) or 0) > limit:
        raise UploadRejected(f"Audio can be at most {limit // (1024 * 1024)} MB.", "file_too_large")
    data = uploaded.read(limit + 1)
    if not data:
        raise UploadRejected("The file is empty.", "empty_file")
    if len(data) > limit:
        raise UploadRejected(f"Audio can be at most {limit // (1024 * 1024)} MB.", "file_too_large")
    mime = sniff_audio(data)
    if mime is None:
        raise UploadRejected("Only MP3, M4A or OGG (Opus/Vorbis) audio can be uploaded.", "unsupported_type")
    return CleanUpload(
        data=data,
        mime_type=mime,
        page_count=1,
        sha256=hashlib.sha256(data).hexdigest(),
        filename=sanitize_filename(getattr(uploaded, "name", ""), EXTENSIONS[mime]),
    )
