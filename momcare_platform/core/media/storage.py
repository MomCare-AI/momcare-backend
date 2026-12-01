"""Which storage holds uploaded documents (``MOMCARE_MEDIA_STORAGE``).

- ``default``: ``STORAGES["default"]`` -- in production the private S3-compatible
  bucket when ``DJANGO_STORAGE_*`` is configured.
- ``database``: Postgres, through the existing ``DatabaseStorage`` (Phase 1's
  home for staff photos). Production's choice while no bucket exists: the OCR
  worker is a separate service that cannot read the web container's disk, and
  a container disk is wiped on every redeploy.
- ``local``: ``MOMCARE_PRIVATE_MEDIA_ROOT`` on this machine's disk (development
  and tests) -- deliberately *outside* ``MEDIA_ROOT``, which ``config/urls.py``
  serves to anyone under DEBUG.

Whatever the backend, files are never served by URL straight from storage:
``links.py`` streams them through Django after checking a short-lived signed
token, so the bucket can stay fully private.
"""

from __future__ import annotations

import os

from django.conf import settings
from django.core.files.storage import FileSystemStorage, Storage, default_storage

from momcare_platform.core.common.storage import DatabaseStorage


class PrivateFileSystemStorage(FileSystemStorage):
    """Local disk outside MEDIA_ROOT, read from settings on every use (so a
    test's per-test directory applies). Has no URL: files leave only through
    the signed download view."""

    @property
    def base_location(self):
        return settings.MOMCARE_PRIVATE_MEDIA_ROOT

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):
        raise NotImplementedError("Private documents have no URL; use core.media.links.mint_link().")


_local = PrivateFileSystemStorage()
_database = DatabaseStorage()


def select_storage() -> Storage:
    choice = getattr(settings, "MOMCARE_MEDIA_STORAGE", "local")
    if choice == "database":
        return _database
    if choice == "default":
        return default_storage
    return _local
