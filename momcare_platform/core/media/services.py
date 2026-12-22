"""Documents: store, attach, delete, extract (Phase 6).

The lifecycle of one upload:

1. ``store_upload`` -- checked (``validation.check_upload``), EXIF stripped,
   saved under a random key, one ``MediaAsset`` row.
2. A pre-fill upload is **unattached** and expires after
   ``MOMCARE_MEDIA_UNATTACHED_HOURS`` (24 h). A Save that uses it either
   ``attach``es it (consent to store documents recorded) or ``discard``s it
   (no consent: the bytes are removed at once, decision D22).
3. ``soft_delete`` hides a document; ``cleanup_media`` removes its bytes after
   the grace period. The row is never deleted.

Extraction: ``start_extraction`` creates the job and hands it to
``enqueue()`` on the ``ocr`` queue (inline when there is no broker);
``run_extraction`` does the work and never raises -- a failure is a ``failed``
job with a reason the client can show.
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
import time
from datetime import timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from momcare_platform.core.common import retention
from momcare_platform.core.common.tasks import enqueue
from momcare_platform.core.media.models import DocumentExtraction, MediaAsset
from momcare_platform.core.media.validation import MIME_PDF, check_audio_upload, check_upload

logger = logging.getLogger(__name__)

# Rendering resolution for PDF pages. 200 dpi keeps A4 text legible to EasyOCR
# while a page stays ~1650x2340 px (the spike read a 300 dpi render correctly
# but slower, with words grouped differently).
PDF_RENDER_DPI = 200

PURPOSE_TO_CATEGORY = {
    DocumentExtraction.PURPOSE_ID_DOCUMENT: MediaAsset.CATEGORY_ID_DOCUMENT,
    DocumentExtraction.PURPOSE_PREGNANCY_RECORD: MediaAsset.CATEGORY_PREGNANCY_RECORD,
    DocumentExtraction.PURPOSE_LAB_REPORT: MediaAsset.CATEGORY_LAB_REPORT,
}


def store_upload(
    uploaded,
    *,
    category: str,
    purpose: str,
    uploaded_by,
    organization=None,
    patient=None,
    owner=None,
    description: str = "",
    attached: bool = False,
    check_report_photo: bool = False,
) -> MediaAsset:
    """Validate and store one file. Raises ``UploadRejected`` (a 400).

    ``check_report_photo``: a lab report photo must also be clear enough to read
    (``quality.py``); nothing is stored when it is not."""
    clean = check_upload(uploaded)
    if check_report_photo:
        from momcare_platform.core.media.quality import check_report_photo as check_photo  # noqa: PLC0415

        check_photo(clean.data, clean.mime_type)
    now = timezone.now()
    asset = MediaAsset(
        organization=organization if organization is not None else (patient.organization if patient else None),
        location=patient.location if patient is not None else None,
        patient=patient,
        owner=owner,
        uploaded_by=uploaded_by,
        category=category,
        purpose=purpose,
        description=description,
        mime_type=clean.mime_type,
        size_bytes=len(clean.data),
        page_count=clean.page_count,
        sha256=clean.sha256,
        original_filename=clean.filename,
        attached_at=now if attached else None,
        expires_at=None if attached else now + timedelta(hours=retention.effective("unattached_uploads")),
    )
    asset.file.save(f"upload.{clean.extension}", ContentFile(clean.data), save=False)
    asset.save()
    return asset


def store_generated(
    data: bytes,
    *,
    filename: str,
    mime_type: str,
    extension: str,
    organization,
    created_by,
    category: str,
    purpose: str,
    expires_at,
) -> MediaAsset:
    """Store a file the server made itself (Phase 12 report exports).

    Not an upload, so ``check_upload`` does not apply (there are no foreign
    bytes to sniff), but it lands in the same private storage under a random
    key and leaves only through a signed link. It stays *unattached* with an
    ``expires_at``, so ``cleanup`` removes it like any expired upload."""
    asset = MediaAsset(
        organization=organization,
        uploaded_by=created_by,
        category=category,
        purpose=purpose,
        mime_type=mime_type,
        size_bytes=len(data),
        page_count=1,
        sha256=hashlib.sha256(data).hexdigest(),
        original_filename=filename[:120],
        attached_at=None,
        expires_at=expires_at,
    )
    asset.file.save(f"export.{extension}", ContentFile(data), save=False)
    asset.save()
    return asset


def store_content_audio(uploaded, *, uploaded_by) -> MediaAsset:
    """Phase 20: a platform content recording from the console. Checked on its
    bytes (``check_audio_upload``), stored under a random key like every
    upload, **attached at once with no expiry** (it is referenced by a content
    version, which is never deleted), and with no hospital, patient or owner:
    only the content endpoints mint its signed link."""
    clean = check_audio_upload(uploaded)
    asset = MediaAsset(
        uploaded_by=uploaded_by,
        category=MediaAsset.CATEGORY_CONTENT_AUDIO,
        purpose=MediaAsset.PURPOSE_CONTENT,
        description="Platform content recording",
        mime_type=clean.mime_type,
        size_bytes=len(clean.data),
        page_count=1,
        sha256=clean.sha256,
        original_filename=clean.filename,
        attached_at=timezone.now(),
        expires_at=None,
    )
    asset.file.save(f"audio.{clean.extension}", ContentFile(clean.data), save=False)
    asset.save()
    return asset


def _remove_blob(asset: MediaAsset) -> None:
    """Delete the bytes (after the surrounding transaction commits, so a
    rolled-back request never leaves a row pointing at nothing)."""
    name = asset.file.name or ""
    storage = asset.file.storage

    def _delete() -> None:
        try:
            storage.delete(name)
        except Exception:  # a missing blob is already the goal
            logger.warning("Could not delete stored document %s", asset.pk, exc_info=True)

    transaction.on_commit(_delete)
    asset.blob_removed_at = timezone.now()


def soft_delete(asset: MediaAsset, *, by=None, reason: str = MediaAsset.DELETED_BY_USER, remove_now: bool = False):
    asset.is_deleted = True
    asset.deleted_at = timezone.now()
    asset.deleted_by = by
    asset.deleted_reason = reason
    fields = ["is_deleted", "deleted_at", "deleted_by", "deleted_reason", "updated_at"]
    if remove_now and asset.blob_removed_at is None:
        _remove_blob(asset)
        fields.append("blob_removed_at")
        # What OCR read from it goes with it.
        asset.extractions.update(lines=[], fields={})
    asset.save(update_fields=fields)


def attach(asset: MediaAsset, *, patient=None, owner=None) -> MediaAsset:
    """A Save kept this pre-fill upload: it now belongs to the record."""
    asset.attached_at = timezone.now()
    asset.expires_at = None
    asset.purpose = MediaAsset.PURPOSE_RECORD
    fields = ["attached_at", "expires_at", "purpose", "updated_at"]
    if patient is not None:
        asset.patient = patient
        asset.location = patient.location
        asset.organization = patient.organization
        fields += ["patient", "location", "organization"]
        asset.extractions.update(organization=patient.organization)
    if owner is not None:
        asset.owner = owner
        fields.append("owner")
    asset.save(update_fields=fields)
    return asset


def discard(asset: MediaAsset, *, by=None) -> None:
    """A Save used this upload's text but storing documents was not agreed:
    the file goes now, not after the grace period (D22)."""
    soft_delete(asset, by=by, reason=MediaAsset.DELETED_NO_CONSENT, remove_now=True)


def prefill_upload_of(asset_id, *, organization=None, owner=None) -> MediaAsset | None:
    """An unsaved, unexpired pre-fill upload: staff pass their ``organization``
    (their hospital's onboarding uploads), she passes ``owner`` (her own ID
    upload, which belongs to no hospital). Anything else is "not found"."""
    if organization is None and owner is None:
        return None
    queryset = MediaAsset.objects.filter(
        pk=asset_id,
        purpose=MediaAsset.PURPOSE_PREFILL,
        attached_at__isnull=True,
        is_deleted=False,
        patient__isnull=True,
        expires_at__gt=timezone.now(),
    )
    if organization is not None:
        queryset = queryset.filter(organization=organization)
    if owner is not None:
        queryset = queryset.filter(owner=owner, organization__isnull=True, category=MediaAsset.CATEGORY_ID_DOCUMENT)
    return queryset.first()


def settle_prefill_uploads(assets, *, keep: bool, by, patient=None, owner=None) -> dict:
    """Attach (consent) or discard (no consent) the pre-fill uploads a Save used."""
    kept, removed = [], []
    for asset in assets:
        if keep:
            attach(asset, patient=patient, owner=owner)
            kept.append(str(asset.pk))
        else:
            discard(asset, by=by)
            removed.append(str(asset.pk))
    return {"kept": kept, "removed": removed}


# ── Extraction ────────────────────────────────────────────────────────────────


def start_extraction(asset: MediaAsset, *, purpose: str, requested_by) -> DocumentExtraction:
    extraction = DocumentExtraction.objects.create(
        asset=asset,
        organization=asset.organization,
        owner=asset.owner,
        requested_by=requested_by,
        purpose=purpose,
    )
    from momcare_platform.core.media.tasks import run_extraction_task  # noqa: PLC0415

    # Inline (no broker): runs here, in this request's tenant context. Queued:
    # after commit, on the ocr worker, which loads the row under bypass_rls().
    enqueue(run_extraction_task, str(extraction.pk), inline=lambda: run_extraction(extraction))
    return extraction


def _render_scale(width_pt: float, height_pt: float) -> float:
    """PDF_RENDER_DPI, but never more pixels than an accepted photo
    (MAX_IMAGE_PIXELS): a one-page PDF whose page is 200 inches square rendered
    to ~40,000 px a side (gigabytes) in the web worker."""
    from momcare_platform.core.media.validation import MAX_IMAGE_PIXELS  # noqa: PLC0415

    scale = PDF_RENDER_DPI / 72
    area = max(float(width_pt), 1.0) * max(float(height_pt), 1.0)
    return min(scale, math.sqrt(MAX_IMAGE_PIXELS / area))


def render_pages(asset: MediaAsset) -> list:
    from PIL import Image  # noqa: PLC0415

    with asset.file.open("rb") as handle:
        data = handle.read()
    if asset.mime_type == MIME_PDF:
        import pypdfium2 as pdfium  # noqa: PLC0415

        pdf = pdfium.PdfDocument(data)
        try:
            pages = []
            for index in range(min(len(pdf), settings.MOMCARE_MEDIA_MAX_PDF_PAGES)):
                page = pdf[index]
                bitmap = page.render(scale=_render_scale(*page.get_size()))
                pages.append(bitmap.to_pil().convert("RGB"))
            return pages
        finally:
            pdf.close()
    image = Image.open(io.BytesIO(data))
    image.load()
    return [image.convert("RGB")]


def run_extraction(extraction: DocumentExtraction) -> DocumentExtraction:
    """Read the document and parse it into form fields. Never raises."""
    from momcare_platform.core.media.ocr.engine import EngineUnavailable, get_engine  # noqa: PLC0415
    from momcare_platform.core.media.ocr.parsers import PARSERS  # noqa: PLC0415

    if extraction.is_finished:
        return extraction  # a redelivered job (acks_late) changes nothing
    started = time.monotonic()
    extraction.status = DocumentExtraction.STATUS_RUNNING
    extraction.started_at = timezone.now()
    extraction.save(update_fields=["status", "started_at", "updated_at"])
    asset = extraction.asset
    try:
        if not asset.has_file:
            raise _JobError("document_deleted", "The document was deleted before it could be read.")
        engine = get_engine()
        extraction.engine = engine.name
        extraction.languages = ",".join(engine.languages)
        try:
            pages = render_pages(asset)
        except Exception as exc:
            raise _JobError("unreadable", "The document could not be opened for reading.") from exc
        ocr_started = time.monotonic()
        lines = engine.read(pages, hint=extraction.purpose)
        extraction.ocr_ms = int((time.monotonic() - ocr_started) * 1000)
        extraction.lines = [line.as_dict() for line in lines]
        extraction.fields = PARSERS[extraction.purpose](lines)
        extraction.status = DocumentExtraction.STATUS_READY
        if not lines:
            extraction.error_code = "no_text"
            extraction.error = "No text was found. Try a sharper, well-lit photo."
    except EngineUnavailable as exc:
        logger.error("OCR engine unavailable: %s", exc)
        _fail(extraction, "ocr_unavailable", "Reading documents is not available on this server right now.")
    except _JobError as exc:
        _fail(extraction, exc.code, str(exc))
    except Exception:
        logger.exception("Extraction %s failed", extraction.pk)
        _fail(extraction, "ocr_error", "The document could not be read. Try again or fill the form by hand.")
    extraction.finished_at = timezone.now()
    extraction.total_ms = int((time.monotonic() - started) * 1000)
    # Review batch 41: the reading takes seconds to minutes. If the file was
    # removed meanwhile (a Save without storage consent, a deletion), what OCR
    # read from it goes too -- before, this save wrote the ID card's text back
    # over the emptied row. And only the job's own fields are written: a full
    # save also wrote the hospital back over a transfer made meanwhile.
    asset_now = MediaAsset.objects.filter(pk=extraction.asset_id).only("is_deleted", "blob_removed_at").first()
    if asset_now is None or not asset_now.has_file:
        extraction.lines = []
        extraction.fields = {}
    extraction.save(
        update_fields=[
            "status",
            "engine",
            "languages",
            "ocr_ms",
            "lines",
            "fields",
            "error_code",
            "error",
            "finished_at",
            "total_ms",
            "updated_at",
        ]
    )
    _tell_requester(extraction)
    _announce_finished(extraction)
    return extraction


def _announce_finished(extraction: DocumentExtraction) -> None:
    """``signals.extraction_finished``: a listener's failure is logged, never
    raised -- the reading itself is saved and stays usable by hand."""
    from momcare_platform.core.media.signals import extraction_finished  # noqa: PLC0415

    for receiver, result in extraction_finished.send_robust(sender=DocumentExtraction, extraction=extraction):
        if isinstance(result, Exception):
            logger.error(
                "extraction_finished receiver %r failed for extraction %s",
                getattr(receiver, "__qualname__", receiver),
                extraction.pk,
                exc_info=result,
            )


def _tell_requester(extraction: DocumentExtraction) -> None:
    """Phase 7: whoever asked for the reading hears that it finished (on a
    worker it can take a while). A lab report is left out: its review sends
    its own notifications, to the care team and then to her."""
    if extraction.requested_by_id is None or extraction.purpose == DocumentExtraction.PURPOSE_LAB_REPORT:
        return
    from momcare_platform.core.notifications.channels import notify  # noqa: PLC0415
    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415

    ready = extraction.status == DocumentExtraction.STATUS_READY
    notify(
        [extraction.requested_by],
        notification_type=Notification.TYPE_DOCUMENT_EXTRACTION_READY,
        text=(
            "Your document has been read. Check the suggested details before saving."
            if ready
            else "Your document could not be read. Please fill in the form by hand or try a clearer photo."
        ),
        target_kind=Notification.TARGET_DOCUMENT_EXTRACTION,
        target_id=extraction.pk,
    )


class _JobError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _fail(extraction: DocumentExtraction, code: str, message: str) -> None:
    extraction.status = DocumentExtraction.STATUS_FAILED
    extraction.error_code = code
    extraction.error = message
    extraction.fields = {}


# ── Readings that never finished ───────────────────────────────────────────────

# The OCR task is killed at five minutes (tasks.py). A killed job never reaches
# its own finish, so without this sweep its reading stayed "running" for ever
# and the person who uploaded it saw "processing" with no end.
STUCK_RUNNING_AFTER = timedelta(minutes=7)
# A job nobody picked up (the OCR worker down): the queue is one at a time, so
# this is generous.
STUCK_QUEUED_AFTER = timedelta(minutes=45)


def expire_stuck_extractions(now=None) -> int:
    """End readings that ran out of time or were never picked up, as failed
    (`ocr_timeout`), and announce them like any other finish. Returns how many."""
    now = now or timezone.now()
    stuck = DocumentExtraction.objects.filter(
        Q(status=DocumentExtraction.STATUS_RUNNING, started_at__lt=now - STUCK_RUNNING_AFTER)
        | Q(status=DocumentExtraction.STATUS_QUEUED, created_at__lt=now - STUCK_QUEUED_AFTER)
    )
    count = 0
    for extraction in stuck.select_related("asset"):
        _fail(
            extraction,
            "ocr_timeout",
            "Reading this document took too long. If it is not a lab report, upload the report itself; "
            "otherwise fill the form by hand.",
        )
        extraction.finished_at = now
        extraction.save(update_fields=["status", "error_code", "error", "fields", "finished_at", "updated_at"])
        _announce_finished(extraction)
        count += 1
    return count


# ── Cleanup ───────────────────────────────────────────────────────────────────


def cleanup(now=None) -> dict:
    """Expired unattached uploads and soft-deleted bytes past the grace period.
    Run under ``bypass_rls()`` (a command / beat task, every hospital)."""
    now = now or timezone.now()
    expired = 0
    for asset in MediaAsset.objects.filter(attached_at__isnull=True, is_deleted=False, expires_at__lt=now):
        with transaction.atomic():
            # Re-read under a lock: a Save attaching it at the expiry moment
            # would otherwise lose the document it just saved.
            locked = (
                MediaAsset.objects.select_for_update()
                .filter(pk=asset.pk, attached_at__isnull=True, is_deleted=False)
                .first()
            )
            if locked is None:
                continue
            soft_delete(locked, reason=MediaAsset.DELETED_EXPIRED, remove_now=True)
        expired += 1
    grace = now - timedelta(days=retention.effective("deleted_documents"))
    purged = 0
    for asset in MediaAsset.objects.filter(is_deleted=True, blob_removed_at__isnull=True, deleted_at__lt=grace):
        with transaction.atomic():
            _remove_blob(asset)
            asset.save(update_fields=["blob_removed_at", "updated_at"])
            asset.extractions.update(lines=[], fields={})
        purged += 1
    return {"expired": expired, "purged": purged}
