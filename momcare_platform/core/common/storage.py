"""A Django Storage backend that keeps file bytes in Postgres instead of on
the container's disk.

Why: Railway's container filesystem is wiped on every redeploy, so anything
written to local disk (the default for a FileField with no ``storage=``)
silently disappears the next time code ships — see ``docs/PLAN.md`` item 1
and ``FileBlob``'s own docstring (``core/organization/models.py``) for the
full reasoning, including why this is Postgres and not a new object-storage
service at this project's current scale.

Applied per-field via ``storage=DatabaseStorage()`` on the handful of
FileFields that need to survive a redeploy — never set as the project's
``STORAGES["default"]``, so anything not explicitly opted in keeps behaving
exactly as it does today.

Files are served back through ``file-blob-download`` (``config/urls.py``)
**only with a short-lived signed link** (Phase 1). Until then the route
answered anyone who knew a file's name, so a staff photo or a hospital's
licence scan was public to whoever had once seen its URL, forever.

How the link is checked, and why it is shaped this way:

- ``url(name)`` -- what every API response that shows a file calls -- appends
  ``?token=`` signed with ``SECRET_KEY`` (``django.core.signing``) and stamped
  with the time. The download view refuses a missing token (401) and a token
  that is forged, for another file, or older than ``SIGNED_FILE_URL_MAX_AGE``
  (15 minutes; 404, which says nothing about whether the file exists).
- The scope check happens where the link is **minted**: a URL only appears in
  a response from a tenant-scoped endpoint the caller was allowed to read
  (their own hospital's staff, their own organisation). An ``<img>`` tag cannot
  send the Authorization header, so the token is the credential, and its short
  life bounds how long a leaked link (a screenshot of devtools, a forwarded
  page) keeps working.
"""

from __future__ import annotations

import posixpath
import uuid

from django.conf import settings
from django.core import signing
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.http import Http404, HttpResponse, JsonResponse
from django.utils.cache import patch_cache_control
from django.utils.deconstruct import deconstructible
from django.views.decorators.http import require_GET


@deconstructible
class DatabaseStorage(Storage):
    def _blob_model(self):
        # Function-local: core.common loads before core.organization is
        # guaranteed ready during Django's app-loading sequence, so a
        # module-level import of a concrete app model here would risk an
        # AppRegistryNotReady error depending on import order.
        from momcare_platform.core.organization.models import FileBlob

        return FileBlob

    def _open(self, name, mode="rb"):  # noqa: ARG002 - Storage's own signature
        blob = self._blob_model().objects.get(name=name)
        return ContentFile(bytes(blob.data), name=name)

    def _save(self, name, content):
        content.seek(0)
        data = content.read()
        self._blob_model().objects.create(
            name=name,
            # UploadedFile (what DRF/Django hand every real upload) carries
            # its MIME type directly - not on ``.file``, a mistake that
            # would have silently sent every future upload out as
            # application/octet-stream, breaking next/image on the frontend.
            content_type=getattr(content, "content_type", "") or "",
            size=len(data),
            data=data,
        )
        return name

    def get_available_name(self, name, max_length=None):  # noqa: ARG002
        """A fresh, collision-proof name for every upload.

        FileSystemStorage detects a collision and suffixes it; a random
        name here makes a collision structurally impossible instead of
        detected-and-renamed, which also means never overwriting a
        previous upload still referenced by an old FileField value.
        """
        directory = posixpath.dirname(name)
        ext = "".join(posixpath.splitext(name)[1:])
        unique = f"{uuid.uuid4().hex}{ext}"
        return posixpath.join(directory, unique) if directory else unique

    def exists(self, name) -> bool:
        return self._blob_model().objects.filter(name=name).exists()

    def size(self, name) -> int:
        return self._blob_model().objects.values_list("size", flat=True).get(name=name)

    def url(self, name) -> str:
        from django.urls import reverse

        return f"{reverse('file-blob-download', kwargs={'name': name})}?token={sign_file_name(name)}"

    def delete(self, name) -> None:
        self._blob_model().objects.filter(name=name).delete()

    def get_created_time(self, name):
        return self._blob_model().objects.values_list("created_at", flat=True).get(name=name)


_SIGNING_SALT = "momcare.private-file"


def sign_file_name(name: str) -> str:
    """A token that proves "this server handed out a link to this file, at this time"."""
    return signing.dumps(name, salt=_SIGNING_SALT, compress=False)


def file_name_from_token(token: str) -> str | None:
    """The file name a token was minted for, or None if forged or expired."""
    try:
        return signing.loads(token, salt=_SIGNING_SALT, max_age=settings.SIGNED_FILE_URL_MAX_AGE)
    except signing.BadSignature:  # SignatureExpired is a subclass
        return None


@require_GET
def file_blob_download(request, name: str):
    """Serve a file stored via ``DatabaseStorage``, given a valid signed link.

    Plain Django view, not DRF — this is bytes-out, not JSON. See the module
    docstring for why the token, not a session, is what is checked.
    """
    from momcare_platform.core.organization.models import FileBlob

    token = request.GET.get("token")
    if not token:
        return JsonResponse({"detail": "This file needs a signed link."}, status=401)
    if file_name_from_token(token) != name:
        raise Http404("No such file.")

    try:
        blob = FileBlob.objects.get(name=name)
    except FileBlob.DoesNotExist:
        raise Http404("No such file.") from None

    response = HttpResponse(bytes(blob.data), content_type=blob.content_type or "application/octet-stream")
    # Cached by this browser only, and no longer than the link itself lives.
    patch_cache_control(response, private=True, max_age=settings.SIGNED_FILE_URL_MAX_AGE)
    # An uploaded file is never allowed to run as a page on the API's origin
    # (an SVG or HTML upload would otherwise be same-origin script).
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'"
    return response
