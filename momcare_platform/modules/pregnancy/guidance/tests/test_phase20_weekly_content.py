"""Phase 20 (design P5 + A4): weekly pregnancy content with its Urdu audio
slot, and tips as overridable content."""

from __future__ import annotations

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.content.models import ContentVersion
from momcare_platform.core.content.tests.test_phase20_content import _Captured
from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.media.tests.fixtures import consent
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.delivery.tests.conftest import record_birth
from momcare_platform.modules.pregnancy.guidance.models import PregnancyTip, WeeklyContent
from momcare_platform.modules.pregnancy.guidance.weekly_seed import WEEKS

pytestmark = pytest.mark.django_db

CONSOLE = "/api/platform-admin/content"
WEEKLY = "/api/my-weekly-content/"
# A real MPEG-1 Layer III frame header after an empty ID3v2 tag.
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x64" + b"\x00" * 2000
OGG = b"OggS\x00\x02" + b"\x00" * 22 + b"\x01\x13OpusHead\x01\x02" + b"\x00" * 500


@pytest.fixture
def root(db, auth):
    user = User.objects.create_user(
        email="root@weekly.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    return auth(user.email)


def post(client, path, headers, body=None):
    return client.post(path, data=body or {}, content_type="application/json", **headers)


def publish(client, headers, kind, key, version_id):
    for name in ("submit", "approve", "publish"):
        response = post(client, f"{CONSOLE}/{kind}/{key}/versions/{version_id}/{name}/", headers)
        assert response.status_code == 200, (name, response.content)


def publish_new(client, headers, kind, key, payload):
    created = post(client, f"{CONSOLE}/{kind}/{key}/versions/", headers, {"payload": payload})
    assert created.status_code == 201, created.content
    publish(client, headers, kind, key, created.json()["id"])
    return created.json()["id"]


# ── The seed ─────────────────────────────────────────────────────────────────


def test_the_seed_is_sourced_bilingual_and_inside_the_key_space():
    rows = list(WeeklyContent.objects.all())
    assert len(rows) == len(WEEKS) == 19
    for row in rows:
        low, high = WeeklyContent.WEEKS[row.stage]
        assert low <= row.week <= high
        assert row.title_ur and row.body_ur and row.source_name and row.source_url.startswith("https://")
        assert row.audio_ur_id is None  # no recording exists yet: content work, deferred
    # The WHO eight-contact weeks are all there.
    assert {12, 20, 26, 30, 34, 36, 38, 40} <= {r.week for r in rows if r.stage == "pregnancy"}


# ── Her app ──────────────────────────────────────────────────────────────────


def test_her_week_and_the_next(client, clinic):
    body = client.get(WEEKLY, **clinic.mother_auth).json()
    assert (body["stage"], body["week"]) == ("pregnancy", 20)  # enrolled 20 weeks ago
    assert body["this_week"]["title_en"] == "Your second contact" and body["this_week"]["key"] == "pregnancy-20"
    assert body["this_week"]["audio_ur"] is None and body["this_week"]["title_ur"]
    assert body["next_week"] is None  # week 21 has no content yet: null, never invented
    assert "Not reviewed by an obstetrician" in body["notice"]

    looked = client.get(WEEKLY, {"week": 23}, **clinic.mother_auth).json()
    assert looked["this_week"] is None and looked["next_week"]["key"] == "pregnancy-24"
    postnatal = client.get(WEEKLY, {"stage": "postnatal", "week": 1}, **clinic.mother_auth).json()
    assert postnatal["this_week"]["title_en"] == "The first week after the birth"
    for params in ({"week": 99}, {"week": "x"}, {"stage": "later", "week": 2}, {"stage": "postnatal"}):
        assert client.get(WEEKLY, params, **clinic.mother_auth).status_code == 400, params
    assert client.get(WEEKLY, **clinic.nurse_auth).status_code == 403


def test_after_the_birth_her_week_is_postnatal(client, clinic):
    record_birth(client, clinic, hours_ago=30)
    body = client.get(WEEKLY, **clinic.mother_auth).json()
    assert (body["stage"], body["week"]) == ("postnatal", 1)
    assert body["this_week"]["key"] == "postnatal-1" and body["next_week"]["key"] == "postnatal-2"


def test_before_enrolment_there_is_no_week(client, auth):
    User.objects.create_user(
        email="early@weekly.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    body = client.get(WEEKLY, **auth("early@weekly.test")).json()
    assert body["stage"] is None and body["this_week"] is None and "enrols" in body["detail"]


def test_the_weekly_content_query_count_is_fixed(client, clinic, root):
    def count() -> int:
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(WEEKLY, **clinic.mother_auth).status_code == 200
        return len(ctx.captured_queries)

    count()  # warms the per-hospital caches (feature switches, hospital status)
    before = count()
    assert before <= 20  # the seeded weeks are read in one query, not one per week
    for week in (20, 21, 22):
        publish_new(
            client,
            root,
            "weekly_content",
            f"pregnancy-{week}",
            {
                "title_en": f"Week {week}",
                "title_ur": "ہفتہ",
                "body_en": "Text.",
                "body_ur": "متن۔",
                "source_name": "Test source",
                "source_url": "https://example.org/source",
            },
        )
    assert count() == before


# ── An override with its Urdu recording ──────────────────────────────────────


def test_a_weekly_override_with_its_recording_goes_through_approval(client, clinic, root):
    upload = client.post(
        f"{CONSOLE}/weekly_content/pregnancy-20/audio/",
        data={"file": SimpleUploadedFile("week-20.mp3", MP3, content_type="text/plain"), "note": "Urdu recording"},
        **root,
    )
    assert upload.status_code == 201, upload.content
    draft = upload.json()
    asset = MediaAsset.objects.get(pk=draft["payload"]["audio_ur"])
    assert (asset.category, asset.mime_type, asset.organization_id, asset.patient_id) == (
        "content_audio",
        "audio/mpeg",
        None,
        None,
    )
    assert asset.expires_at is None and asset.attached_at is not None
    # The rest of the payload came from what is served now (the seed).
    assert draft["payload"]["title_en"] == "Your second contact" and draft["status"] == "draft"
    # Not served until approved and published.
    assert client.get(WEEKLY, **clinic.mother_auth).json()["this_week"]["audio_ur"] is None

    publish(client, root, "weekly_content", "pregnancy-20", draft["id"])
    audio = client.get(WEEKLY, **clinic.mother_auth).json()["this_week"]["audio_ur"]
    assert audio["mime_type"] == "audio/mpeg" and audio["expires_in"] == settings.MOMCARE_MEDIA_LINK_MAX_AGE
    download = client.get(audio["url"].split("testserver", 1)[1])
    assert download.status_code == 200 and download["Content-Type"] == "audio/mpeg"
    assert b"".join(download.streaming_content) == MP3
    # Platform content is nobody's personal data: no access-audit rows for
    # minting or downloading its link.
    assert not AuditLog.objects.filter(resource="media-asset", resource_id=str(asset.pk)).exists()


def test_an_ogg_recording_is_accepted_and_anything_else_refused(client, root):
    ogg = client.post(
        f"{CONSOLE}/weekly_content/postnatal-2/audio/",
        data={"file": SimpleUploadedFile("week.ogg", OGG)},
        **root,
    )
    assert ogg.status_code == 201 and MediaAsset.objects.get(pk=ogg.json()["payload"]["audio_ur"]).mime_type == (
        "audio/ogg"
    )
    for name, data in (
        ("fake.mp3", b"\x89PNG\r\n\x1a\n" + b"\x00" * 100),  # a PNG renamed
        ("fake.mp3", b"<html><script>alert(1)</script></html>"),
        ("bad-frame.mp3", b"\xff\xfe\x00\x00" + b"\x00" * 100),  # sync bits but no valid layer III header
    ):
        refused = client.post(
            f"{CONSOLE}/weekly_content/pregnancy-24/audio/", data={"file": SimpleUploadedFile(name, data)}, **root
        )
        assert refused.status_code == 400 and refused.json()["code"] == "unsupported_type", name
    big = client.post(
        f"{CONSOLE}/weekly_content/pregnancy-24/audio/",
        data={"file": SimpleUploadedFile("big.mp3", MP3[:14] + b"\x00" * (settings.MOMCARE_CONTENT_AUDIO_MAX_BYTES))},
        **root,
    )
    assert big.status_code == 400 and big.json()["code"] == "file_too_large"
    orphan = client.post(
        f"{CONSOLE}/weekly_content/pregnancy-21/audio/", data={"file": SimpleUploadedFile("w.mp3", MP3)}, **root
    )
    assert orphan.status_code == 409 and orphan.json()["code"] == "no_content"  # week 21 has no text yet
    assert MediaAsset.objects.filter(category="content_audio").count() == 1  # only the Ogg: nothing orphaned
    assert client.post(f"{CONSOLE}/tip/x-tip/audio/", data={}, **root).status_code == 404  # no audio slot
    assert client.post(f"{CONSOLE}/weekly_content/pregnancy-99/audio/", data={}, **root).status_code == 400


def test_her_document_upload_still_refuses_audio(client, clinic):
    """The audio check is for the console's content upload only."""
    consent(clinic.patient)
    response = client.post(
        "/api/my-documents/",
        data={"file": SimpleUploadedFile("lab.mp3", MP3), "category": "lab_report"},
        **clinic.mother_auth,
    )
    assert response.status_code == 400


def test_a_recording_id_must_exist(client, root):
    response = post(
        client,
        f"{CONSOLE}/weekly_content/pregnancy-20/versions/",
        root,
        {"payload": {"audio_ur": "00000000-0000-0000-0000-000000000000"}},
    )
    assert response.status_code == 400 and "audio_ur" in response.json()


# ── Tips are overridable content ─────────────────────────────────────────────


def tips(client, clinic, week=20) -> dict[str, dict]:
    body = client.get("/api/my-tips/", {"week": week}, **clinic.mother_auth).json()
    return {tip["title_en"]: tip for tip in body["tips"]}


def test_a_tip_override_a_new_tip_and_a_hidden_tip(client, clinic, root):
    seeded = PregnancyTip.objects.get(title_en="Your baby's first movements")
    publish_new(client, root, "tip", str(seeded.pk), {"title_en": "Feeling your baby move"})
    shown = tips(client, clinic)
    assert "Feeling your baby move" in shown and "Your baby's first movements" not in shown
    assert shown["Feeling your baby move"]["id"] == str(seeded.pk)
    assert shown["Feeling your baby move"]["title_ur"] == seeded.title_ur  # left out = kept

    publish_new(
        client,
        root,
        "tip",
        "drink-water",
        {
            "week_from": 18,
            "week_to": 22,
            "title_en": "Drink water often",
            "title_ur": "پانی اکثر پئیں",
            "body_en": "Keep a bottle of clean water with you.",
            "body_ur": "صاف پانی کی بوتل ساتھ رکھیں۔",
            "source_name": "Test source",
            "source_url": "https://example.org/water",
        },
    )
    assert tips(client, clinic)["Drink water often"]["key"] == "drink-water"
    assert "Drink water often" not in tips(client, clinic, week=30)

    publish_new(client, root, "tip", str(seeded.pk), {"active": False})
    assert "Feeling your baby move" not in tips(client, clinic)
    home = client.get("/api/my-home/", **clinic.mother_auth).json()
    assert "Drink water often" in [t["title_en"] for t in home["tips"]]


def test_a_broken_tip_override_falls_back_to_the_seeded_tip(client, clinic, root):
    seeded = PregnancyTip.objects.get(title_en="Your baby's first movements")
    admin = User.objects.get(email="root@weekly.test")
    broken = ContentVersion.objects.create(
        kind="tip",
        key=str(seeded.pk),
        number=1,
        payload={"title_en": "", "week_from": 50},
        status="published",
        created_by=admin,
    )
    with _Captured("momcare_platform.core.content.services") as captured:
        shown = tips(client, clinic)
    assert "Your baby's first movements" in shown
    assert str(broken.pk) in captured.text() and "week_from" not in captured.text()


def test_bad_tips_are_refused(client, root):
    for key, payload, field in (
        ("Not A Slug!", {}, None),
        ("00000000-0000-0000-0000-000000000000", {}, None),
        ("new-tip", {"week_from": 30, "week_to": 20}, "week_to"),
        ("new-tip", {"source_url": "http://insecure.example"}, "source_url"),
    ):
        response = post(client, f"{CONSOLE}/tip/{key}/versions/", root, {"payload": payload})
        assert response.status_code in (400, 404), (key, response.content)
        if field:
            assert field in response.json(), response.content


def test_a_recording_refused_after_it_was_stored_leaves_no_file(client, root, monkeypatch):
    """The draft was submitted meanwhile (or the payload refused): the stored
    recording never expires, so it stayed forever with nothing pointing at it."""
    from momcare_platform.core.content import services as content_services  # noqa: PLC0415

    def refuse(*args, **kwargs):
        raise content_services.ContentRefused("not_draft", "Only a draft can be edited.")

    monkeypatch.setattr(content_services, "create_version", refuse)
    response = client.post(
        f"{CONSOLE}/weekly_content/pregnancy-20/audio/", data={"file": SimpleUploadedFile("w.mp3", MP3)}, **root
    )
    assert response.status_code == 409, response.content
    assert not MediaAsset.objects.filter(category="content_audio", is_deleted=False).exists()
