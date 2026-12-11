"""Phase 7 feeds: staff ``/api/notifications/`` and her ``/api/my-notifications/``.

Own notifications only: someone else's id is a 404 like an id that does not
exist, and another hospital's row never appears (scoping + RLS)."""

from __future__ import annotations

import json

import pytest
from django.conf import settings

from momcare_platform.core.notifications.channels import (
    ChannelNotAvailable,
    PushChannel,
    SmsChannel,
    notify,
)
from momcare_platform.core.notifications.models import Notification, NotificationPreference
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db

FEED = "/api/notifications/"
MINE = "/api/my-notifications/"
PATIENT_PASSWORD = "MotherPass!2026"


def make(recipient, *, kind=Notification.TYPE_PATIENT_JOIN_REQUEST, text="Something happened.", read=False):
    row = Notification.objects.create(
        organization_id=recipient.organization_id,
        recipient=recipient,
        notification_type=kind,
        message=text,
        target_kind=Notification.TARGET_JOIN_REQUEST,
    )
    if read:
        row.mark_read()
    return row


def make_mother(email, org=None):
    user = User.objects.create_user(
        email=email,
        password=PATIENT_PASSWORD,
        first_name="Mother",
        last_name="Feed",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    if org is not None:
        user.organization = org
        user.save(update_fields=["organization"])
    return user


@pytest.fixture
def two_hospitals(make_hospital, make_staff):
    alpha = make_hospital("Alpha Feed Hospital")
    beta = make_hospital("Beta Feed Hospital")
    alpha.nurse = make_staff(alpha.org, settings.ROLE_NURSE, email="nurse@alphafeed.test")
    return alpha, beta


# ── Staff feed ────────────────────────────────────────────────────────────────


def test_staff_see_only_their_own_notifications(client, auth, two_hospitals):
    alpha, beta = two_hospitals
    make(alpha.admin, text="For the admin.")
    make(alpha.nurse, text="For the nurse.")
    make(beta.admin, text="Another hospital.")

    body = client.get(FEED, **auth(alpha.admin.email)).json()

    assert [row["message"] for row in body["results"]] == ["For the admin."]
    assert body["unread_count"] == 1
    assert body["results"][0]["target"] is None or body["results"][0]["target"]["kind"] == "join_request"


def test_filters_by_read_state_and_type(client, auth, two_hospitals):
    alpha, _ = two_hospitals
    make(alpha.admin, text="Unread join.")
    make(alpha.admin, text="Read join.", read=True)
    make(alpha.admin, kind=Notification.TYPE_ALERT_RAISED, text="An alert.")
    headers = auth(alpha.admin.email)

    unread = client.get(f"{FEED}?is_read=false", **headers).json()
    alerts = client.get(f"{FEED}?type=alert_raised", **headers).json()

    assert {row["message"] for row in unread["results"]} == {"Unread join.", "An alert."}
    assert [row["message"] for row in alerts["results"]] == ["An alert."]
    assert alerts["unread_count"] == 2  # the badge ignores the filters


def test_unread_count_mark_read_and_mark_all(client, auth, two_hospitals):
    alpha, _ = two_hospitals
    first = make(alpha.admin)
    make(alpha.admin)
    other = make(alpha.nurse)
    headers = auth(alpha.admin.email)

    assert client.get(f"{FEED}unread-count/", **headers).json() == {"unread_count": 2}
    marked = client.post(f"{FEED}{first.id}/mark-read/", **headers)
    assert marked.status_code == 200 and marked.json()["is_read"] is True
    assert client.get(f"{FEED}unread-count/", **headers).json() == {"unread_count": 1}

    everything = client.post(f"{FEED}mark-all-read/", **headers).json()
    assert everything == {"marked": 1, "unread_count": 0}
    other.refresh_from_db()
    assert other.is_read is False  # the nurse's own row is untouched


def test_another_persons_notification_is_404(client, auth, two_hospitals):
    alpha, beta = two_hospitals
    colleague = make(alpha.nurse)
    elsewhere = make(beta.admin)
    headers = auth(alpha.admin.email)

    for row in (colleague, elsewhere):
        response = client.post(f"{FEED}{row.id}/mark-read/", **headers)
        assert response.status_code == 404
        row.refresh_from_db()
        assert row.is_read is False


def test_a_row_of_another_hospital_is_hidden_even_if_addressed_to_you(client, auth, two_hospitals):
    """Scope before lookup: the row's hospital must be the caller's too."""
    alpha, beta = two_hospitals
    stray = Notification.objects.create(
        organization=beta.org,
        recipient=alpha.admin,
        notification_type=Notification.TYPE_PATIENT_JOIN_REQUEST,
        message="Wrong hospital.",
    )
    headers = auth(alpha.admin.email)

    assert client.get(FEED, **headers).json()["count"] == 0
    assert client.post(f"{FEED}{stray.id}/mark-read/", **headers).status_code == 404


def test_old_organization_paths_are_aliases(client, auth, two_hospitals):
    """The live portal's bell calls these; same rows, same shape."""
    alpha, _ = two_hospitals
    row = make(alpha.admin, text="Via the old path.")
    headers = auth(alpha.admin.email)

    body = client.get("/api/organization/me/notifications/", **headers).json()
    assert body["unread_count"] == 1 and body["results"][0]["related_object_id"] is None
    marked = client.post(f"/api/organization/me/notifications/{row.id}/mark-read/", **headers)
    assert marked.status_code == 200 and marked.json()["is_read"] is True


def test_a_patient_cannot_use_the_staff_feed(client, auth, two_hospitals):
    alpha, _ = two_hospitals
    mother = make_mother("mother@stafffeed.test", alpha.org)
    assert client.get(FEED, **auth(mother.email, PATIENT_PASSWORD)).status_code == 403


# ── Her feed ──────────────────────────────────────────────────────────────────


def test_her_feed_before_enrolment(client, auth):
    """No hospital yet: her rows have no organization, read under the bypass
    filtered on her own account."""
    mother = make_mother("early@myfeed.test")
    other = make_mother("other@myfeed.test")
    mine = make(mother, kind=Notification.TYPE_DOCUMENT_EXTRACTION_READY, text="Your document has been read.")
    theirs = make(other, text="Not hers.")
    headers = auth(mother.email, PATIENT_PASSWORD)

    body = client.get(MINE, **headers).json()
    assert [row["message"] for row in body["results"]] == ["Your document has been read."]
    assert client.get(f"{MINE}unread-count/", **headers).json() == {"unread_count": 1}
    assert client.post(f"{MINE}{theirs.id}/mark-read/", **headers).status_code == 404
    assert client.post(f"{MINE}{mine.id}/mark-read/", **headers).json()["is_read"] is True
    assert client.post(f"{MINE}mark-all-read/", **headers).json() == {"marked": 0, "unread_count": 0}
    theirs.refresh_from_db()
    assert theirs.is_read is False


def test_she_deletes_one_of_her_own_notices_and_nobody_elses(client, auth, two_hospitals):
    # Asked for by the app, 11 Dec 2026: one notice off her feed; someone else's is 404.
    alpha, _ = two_hospitals
    mother = make_mother("delete@myfeed.test", org=alpha.org)
    other = make_mother("keep@myfeed.test")
    first = make(mother, kind=Notification.TYPE_DOCUMENT_EXTRACTION_READY, text="Read.")
    second = make(mother, kind=Notification.TYPE_DOCUMENT_EXTRACTION_READY, text="Also read.")
    theirs = make(other, text="Not hers.")
    staff_row = make(alpha.admin, text="Staff only.")
    headers = auth(mother.email, PATIENT_PASSWORD)

    assert client.delete(f"{MINE}{first.id}/", **headers).status_code == 204
    body = client.get(MINE, **headers).json()
    assert [row["message"] for row in body["results"]] == ["Also read."]
    assert body["unread_count"] == 1
    assert client.delete(f"{MINE}{first.id}/", **headers).status_code == 404  # already gone
    assert client.delete(f"{MINE}{theirs.id}/", **headers).status_code == 404
    assert client.delete(f"{MINE}{staff_row.id}/", **headers).status_code == 404
    assert Notification.objects.filter(pk__in=[second.pk, theirs.pk, staff_row.pk]).count() == 3
    # Staff have no delete on her route.
    assert client.delete(f"{MINE}{second.id}/", **auth(alpha.admin.email)).status_code == 403


def test_staff_cannot_use_her_feed(client, auth, two_hospitals):
    alpha, _ = two_hospitals
    assert client.get(MINE, **auth(alpha.admin.email)).status_code == 403


# ── Preferences ───────────────────────────────────────────────────────────────


def test_staff_can_mute_non_critical_but_never_critical_email(client, auth, two_hospitals):
    alpha, _ = two_hospitals
    headers = auth(alpha.nurse.email)
    url = f"{FEED}preferences/"

    assert client.get(url, **headers).json()["email_critical_alerts"] is True
    muted = client.patch(
        url, data=json.dumps({"email_non_critical": False}), content_type="application/json", **headers
    )
    assert muted.status_code == 200
    assert muted.json() == {**muted.json(), "email_non_critical": False, "email_critical_alerts": True}
    assert NotificationPreference.objects.get(user=alpha.nurse).email_non_critical is False

    refused = client.patch(
        url, data=json.dumps({"email_critical_alerts": False}), content_type="application/json", **headers
    )
    assert refused.status_code == 400
    assert "cannot be turned off" in json.dumps(refused.json())


# ── The channel seam ──────────────────────────────────────────────────────────


def test_push_and_sms_are_not_registered(two_hospitals):
    alpha, _ = two_hospitals
    with pytest.raises(ChannelNotAvailable):
        notify([alpha.admin], notification_type=Notification.TYPE_ALERT_RAISED, text="x", channels=("in_app", "push"))
    # Nothing half-delivered: the in-app row was not written either.
    assert not Notification.objects.filter(recipient=alpha.admin).exists()
    with pytest.raises(NotImplementedError):
        PushChannel().deliver(None)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        SmsChannel().deliver(None)  # type: ignore[arg-type]


def test_notify_writes_one_row_per_distinct_recipient(two_hospitals):
    alpha, _ = two_hospitals
    message = notify(
        [alpha.admin, alpha.nurse, alpha.admin, None],
        notification_type=Notification.TYPE_CARE_PLAN_READY,
        text="Ready.",
        target_kind=Notification.TARGET_CARE_PLAN,
        target_id=alpha.org.id,
    )
    assert len(message.results["in_app"]) == 2
    row = Notification.objects.get(recipient=alpha.nurse)
    assert row.organization_id == alpha.org.id
    assert row.target == {"kind": "care_plan", "id": str(alpha.org.id)}
