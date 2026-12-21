"""Short-lived signed links for documents, and the download behind them.

The same design as Phase 1's private files (``core/common/storage.py``): the
**scope check happens where the link is minted** -- only a tenant-scoped API
endpoint the caller was allowed to read hands one out -- and the link itself
is the credential, because an ``<img>`` tag cannot send an Authorization
header. Differences, all stricter:

- the token names the asset *and* the user it was minted for, so the audit
  row of the download says who;
- it lives ``MOMCARE_MEDIA_LINK_MAX_AGE`` (5 minutes, not 15);
- a soft-deleted document stops downloading at once, whatever the token says;
- the bytes are streamed through Django from whichever storage holds them, so
  the bucket stays private (no public or presigned bucket URLs).

Every mint and every download writes an ``AuditLog`` row (resource
``media-asset``).
"""

from __future__ import annotations

from django.conf import settings
from django.core import signing
from django.http import FileResponse, Http404, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_GET

from momcare_platform.core.common.rls import bypass_rls

_SALT = "momcare.media-asset"
AUDIT_RESOURCE = "media-asset"


def _client_ip(request) -> str | None:
    from momcare_platform.core.common.net import client_ip  # noqa: PLC0415

    return client_ip(request)


def audit(*, user, asset_id, request=None, endpoint: str = "") -> None:
    """One READ row per link minted or file served. Written under the bypass:
    a download has no tenant context (the token is the credential), and her
    own pre-hospital documents have no hospital at all. Writing reads nothing."""
    from momcare_platform.core.organization.models import AuditLog  # noqa: PLC0415

    with bypass_rls():
        AuditLog.objects.create(
            user=user if (user is not None and getattr(user, "is_authenticated", False)) else None,
            action=AuditLog.ACTION_READ,
            resource=AUDIT_RESOURCE,
            resource_id=str(asset_id),
            ip_address=_client_ip(request),
            endpoint=(endpoint or (request.path if request is not None else ""))[:255],
        )


def mint_link(asset, *, request, audited: bool = True) -> dict:
    """The response body of a "file link" endpoint. Call only after the
    caller's scope check found ``asset``. ``audited=False`` only for platform
    content (Phase 20: a weekly recording is nobody's personal data, and the
    audit log records access to personal data)."""
    token = signing.dumps({"a": str(asset.pk), "u": str(request.user.pk)}, salt=_SALT, compress=False)
    path = reverse("media-asset-download", kwargs={"asset_id": asset.pk})
    if audited:
        audit(user=request.user, asset_id=asset.pk, request=request)
    return {
        "url": request.build_absolute_uri(f"{path}?token={token}"),
        "expires_in": settings.MOMCARE_MEDIA_LINK_MAX_AGE,
        "mime_type": asset.mime_type,
        "filename": asset.original_filename,
    }


def _payload(token: str) -> dict | None:
    try:
        return signing.loads(token, salt=_SALT, max_age=settings.MOMCARE_MEDIA_LINK_MAX_AGE)
    except signing.BadSignature:  # SignatureExpired is a subclass
        return None


@require_GET
def download(request, asset_id):
    from momcare_platform.core.media.models import MediaAsset  # noqa: PLC0415
    from momcare_platform.core.users.models import User  # noqa: PLC0415

    token = request.GET.get("token")
    if not token:
        return JsonResponse({"detail": "This document needs a signed link."}, status=401)
    payload = _payload(token)
    if payload is None or payload.get("a") != str(asset_id):
        raise Http404("No such document.")
    with bypass_rls():
        asset = MediaAsset.objects.filter(pk=asset_id).first()
        if asset is None or not asset.has_file:
            raise Http404("No such document.")
        # Past its expiry a file is gone, even before cleanup_media (hourly)
        # removes the bytes (review batch 55: a patient-list export was served
        # for up to an hour after it expired). Saved documents have no expiry.
        if asset.expires_at is not None and asset.expires_at <= timezone.now():
            raise Http404("No such document.")
        user = User.objects.filter(pk=payload.get("u")).first()
        try:
            handle = asset.file.open("rb")
        except FileNotFoundError, OSError:
            raise Http404("No such document.") from None
    if asset.category != MediaAsset.CATEGORY_CONTENT_AUDIO:
        audit(user=user, asset_id=asset.pk, request=request)
    response = FileResponse(handle, content_type=asset.mime_type)
    # A report export (Phase 12) or her data export (Phase 13) is a file to
    # save; a document is shown in place.
    saved = (
        MediaAsset.CATEGORY_REPORT_EXPORT,
        MediaAsset.CATEGORY_DATA_EXPORT,
        MediaAsset.CATEGORY_CLINICAL_PRINTOUT,  # Phase 18
        MediaAsset.CATEGORY_INVOICE,  # Phase 23
        MediaAsset.CATEGORY_COMPLIANCE_EXPORT,  # Phase 23
        MediaAsset.CATEGORY_BULK_IMPORT,  # Phase 23 (never linked today; a CSV is a file to save)
    )
    disposition = "attachment" if asset.category in saved else "inline"
    # Review batch 59: a name outside Latin-1 (an Urdu file name, kept by
    # ``sanitize_filename``) made Django MIME-encode the whole header, losing
    # ``inline`` and the name. An ASCII fallback plus RFC 6266 ``filename*``.
    header = content_disposition_header(disposition == "attachment", asset.original_filename or "document")
    if header:  # always: Django returns None only when there is no file name
        response["Content-Disposition"] = header
    response["Content-Length"] = str(asset.size_bytes)
    response["Cache-Control"] = f"private, max-age={settings.MOMCARE_MEDIA_LINK_MAX_AGE}"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'"
    response["Referrer-Policy"] = "no-referrer"
    return response
