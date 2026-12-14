"""Review batch 22: the weekly content's Urdu recording upload.

Each test failed before its fix:
- a ``note`` sent as a file part answered 500 after the recording was stored;
- a draft's replaced recording stayed stored forever with nothing naming it.
"""

from __future__ import annotations

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from momcare_platform.core.content.models import ContentVersion
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.modules.pregnancy.guidance.tests.test_phase20_weekly_content import (  # noqa: F401 -- fixture
    CONSOLE,
    MP3,
    post,
    publish,
    root,
)

pytestmark = pytest.mark.django_db

URL = f"{CONSOLE}/weekly_content/pregnancy-20/audio/"


def _upload(client, headers, **extra):
    return client.post(URL, data={"file": SimpleUploadedFile("w.mp3", MP3), **extra}, **headers)


def test_a_note_sent_as_a_file_is_refused_before_anything_is_stored(client, root):  # noqa: F811
    response = _upload(client, root, note=SimpleUploadedFile("note.txt", b"hello"))
    assert response.status_code == 400 and "note" in response.json()
    assert not MediaAsset.objects.filter(category="content_audio").exists()


def test_a_replaced_recording_on_a_draft_is_removed(client, root):  # noqa: F811
    first = _upload(client, root)
    assert first.status_code == 201, first.content
    draft = first.json()
    old_id = draft["payload"]["audio_ur"]

    second = _upload(client, root, version=draft["id"])
    assert second.status_code == 201, second.content
    assert second.json()["payload"]["audio_ur"] != old_id
    old = MediaAsset.objects.get(pk=old_id)
    assert old.is_deleted and old.blob_removed_at is not None
    assert not MediaAsset.objects.get(pk=second.json()["payload"]["audio_ur"]).is_deleted


def test_a_recording_another_version_still_names_is_kept(client, root):  # noqa: F811
    first = _upload(client, root)
    published = first.json()
    publish(client, root, "weekly_content", "pregnancy-20", published["id"])
    kept_id = published["payload"]["audio_ur"]

    # A new draft carrying the published recording, then given a new one.
    created = post(client, f"{CONSOLE}/weekly_content/pregnancy-20/versions/", root, {"payload": published["payload"]})
    assert created.status_code == 201, created.content
    replaced = _upload(client, root, version=created.json()["id"])
    assert replaced.status_code == 201, replaced.content

    kept = MediaAsset.objects.get(pk=kept_id)
    assert not kept.is_deleted and kept.blob_removed_at is None
    assert ContentVersion.objects.get(pk=published["id"]).status == ContentVersion.STATUS_PUBLISHED
