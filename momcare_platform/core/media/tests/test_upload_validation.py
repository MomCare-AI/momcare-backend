"""Upload checks on the bytes themselves (Phase 6)."""

import io

import pytest
from PIL import Image

from momcare_platform.core.media.tests.helpers import jpeg_with_exif, pdf_bytes, png_bytes, upload, webp_bytes
from momcare_platform.core.media.validation import (
    MIME_JPEG,
    MIME_PDF,
    MIME_PNG,
    MIME_WEBP,
    UploadRejected,
    check_upload,
    sanitize_filename,
)


@pytest.mark.parametrize(
    ("data", "mime"),
    [(png_bytes(), MIME_PNG), (jpeg_with_exif(), MIME_JPEG), (webp_bytes(), MIME_WEBP), (pdf_bytes(), MIME_PDF)],
)
def test_the_type_comes_from_the_bytes_not_the_client(data, mime):
    # Every file claims to be a PNG; only the bytes decide.
    clean = check_upload(upload(data, name="x.png", content_type="image/png"))
    assert clean.mime_type == mime
    assert clean.filename.endswith("." + clean.extension)


@pytest.mark.parametrize(
    "data",
    [
        b"MZ\x90\x00 this is a windows executable",
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b"<html><script>alert(1)</script></html>",
        b"GIF89a....",
    ],
)
def test_anything_else_is_refused_whatever_it_is_called(data):
    with pytest.raises(UploadRejected) as exc:
        check_upload(upload(data, name="scan.jpg", content_type="image/jpeg"))
    assert exc.value.code == "unsupported_type"


def test_exif_is_stripped_and_orientation_applied():
    raw = jpeg_with_exif(size=(120, 80))
    assert Image.open(io.BytesIO(raw)).getexif()  # the fixture really has EXIF
    clean = check_upload(upload(raw, name="phone.jpg", content_type="image/jpeg"))
    stored = Image.open(io.BytesIO(clean.data))
    assert not stored.getexif()
    assert b"PhoneMaker" not in clean.data
    # Orientation 6 was applied to the pixels: the stored image is portrait.
    assert stored.size == (80, 120)


def test_an_image_over_10_mb_is_refused(settings):
    settings.MOMCARE_MEDIA_MAX_IMAGE_BYTES = 1000
    with pytest.raises(UploadRejected) as exc:
        check_upload(upload(png_bytes(size=(400, 400), text="x" * 50) + b"\0" * 2000))
    assert exc.value.code == "file_too_large"


def test_a_pdf_over_10_pages_is_refused():
    with pytest.raises(UploadRejected) as exc:
        check_upload(upload(pdf_bytes(pages=11), name="r.pdf", content_type="application/pdf"))
    assert exc.value.code == "too_many_pages"
    assert check_upload(upload(pdf_bytes(pages=10), name="r.pdf")).page_count == 10


def test_a_broken_pdf_or_image_is_refused():
    with pytest.raises(UploadRejected):
        check_upload(upload(b"%PDF-1.7 this is not really a pdf", name="r.pdf"))
    with pytest.raises(UploadRejected):
        check_upload(upload(b"\x89PNG\r\n\x1a\n" + b"\0" * 40))


def test_an_empty_file_is_refused():
    with pytest.raises(UploadRejected) as exc:
        check_upload(upload(b""))
    assert exc.value.code == "empty_file"


def test_filenames_lose_paths_and_odd_characters():
    assert sanitize_filename("../../etc/passwd", "png") == "passwd.png"
    assert sanitize_filename('C:\\Users\\a\\"lab"; rm -rf.jpg', "jpg") == "lab_ rm -rf.jpg"
    assert sanitize_filename("", "pdf") == "document.pdf"
    assert sanitize_filename("Ayesha CBC 2026.HEIC", "jpg") == "Ayesha CBC 2026.jpg"
