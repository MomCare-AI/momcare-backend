"""Phase 20 (design A5): the support desk -- who opens and sees what, the
patient-details screen, the console's replies, notes, status and redaction,
the requester's email and notifications -- and announcements."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core import mail
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import PASSWORD as NGO_PASSWORD
from momcare_platform.core.ngo.tests.fixtures import make_coordinator, make_ngo
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.support.models import Announcement, SupportMessage, SupportTicket
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db

TICKETS = "/api/support/tickets/"
CONSOLE = "/api/platform-admin/support/tickets/"
SUBJECT = "Cannot export the monthly report"
BODY = "The export button spins and never finishes since this morning."
GOOD: dict = {
    "subject": SUBJECT,
    "category": "bug",
    "priority": "high",
    "body": BODY,
    "confirm_no_patient_details": True,
}


def post(client, path, headers, body=None):
    return client.post(path, data=body or {}, content_type="application/json", **headers)


@pytest.fixture
def desk(make_hospital, make_staff, auth):
    a = make_hospital("Desk Hospital")
    b = make_hospital("Other Desk Hospital")
    nurse = make_staff(a.org, settings.ROLE_NURSE, "nurse@desk.test")
    provider = make_staff(a.org, settings.ROLE_PROVIDER, "provider@desk.test")
    other_nurse = make_staff(b.org, settings.ROLE_NURSE, "far-nurse@otherdesk.test")
    hope = make_ngo("Desk Foundation")
    coordinator = make_coordinator(hope.ngo, "coordinator@deskfoundation.test")
    root = User.objects.create_user(
        email="root@desk.test",
        password=DEFAULT_PASSWORD,
        first_name="Platform",
        last_name="One",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    second_root = User.objects.create_user(
        email="root2@desk.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    patient = onboard_patient(
        organization=a.org,
        patient_data={
            "first_name": "Ayesha",
            "last_name": "Siddiqui",
            "mrn": "MRN-55021",
            "national_id": "61101-7654321-1",
            "phone": "03004445556",
        },
        pregnancy_data={"edd": timezone.localdate() + timedelta(days=90)},
    )
    mother = User.objects.create_user(
        email="ayesha@desk.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        organization=a.org,
        is_email_verified=True,
    )
    patient.user = mother
    patient.save(update_fields=["user"])
    mail.outbox.clear()
    return SimpleNamespace(
        a=a,
        b=b,
        nurse=nurse,
        hope=hope,
        coordinator=coordinator,
        root=root,
        second_root=second_root,
        nurse_auth=auth(nurse.email),
        provider_auth=auth(provider.email),
        admin_auth=auth(a.admin.email),
        other_auth=auth(b.admin.email),
        other_nurse_auth=auth(other_nurse.email),
        ngo_admin_auth=auth(hope.admin.email, NGO_PASSWORD),
        coordinator_auth=auth(coordinator.email, NGO_PASSWORD),
        root_auth=auth(root.email),
        second_root_auth=auth(second_root.email),
        mother_auth=auth(mother.email),
    )


def open_ticket(client, headers, **changes):
    response = post(client, TICKETS, headers, {**GOOD, **changes})
    assert response.status_code == 201, response.content
    return response.json()


# ── Opening a request ────────────────────────────────────────────────────────


def test_a_nurse_opens_a_request_and_the_platform_team_is_told(client, desk):
    ticket = open_ticket(client, desk.nurse_auth)
    assert ticket["reference"].startswith("T-") and ticket["status"] == "open"
    assert ticket["requester"] == {"name": "Nurse User", "email": "nurse@desk.test", "is_me": True}
    assert ticket["tenant"] == {"kind": "hospital", "name": "Desk Hospital"}
    assert [m["body"] for m in ticket["messages"]] == [GOOD["body"]]
    assert "Never put patient details" in ticket["notice"]
    stored = SupportTicket.objects.get(pk=ticket["id"])
    assert (stored.organization_id, stored.ngo_id) == (desk.a.org.pk, None)

    notes = Notification.objects.filter(notification_type="support_ticket_created")
    assert {n.recipient_id for n in notes} == {desk.root.pk, desk.second_root.pk}
    assert all(n.organization_id is None and SUBJECT not in n.message for n in notes)
    feed = client.get("/api/platform-admin/notifications/", **desk.root_auth).json()
    assert feed["unread_count"] == 1 and feed["results"][0]["notification_type"] == "support_ticket_created"
    note_id = feed["results"][0]["id"]
    assert post(client, f"/api/platform-admin/notifications/{note_id}/mark-read/", desk.root_auth).status_code == 200
    assert client.get("/api/platform-admin/notifications/unread-count/", **desk.root_auth).json()["unread_count"] == 0
    assert client.get("/api/platform-admin/notifications/", **desk.nurse_auth).status_code == 403


def test_the_requester_must_confirm_there_are_no_patient_details(client, desk):
    for confirm in (False, None):
        body = {**GOOD, "confirm_no_patient_details": confirm} if confirm is not None else dict(GOOD)
        if confirm is None:
            body.pop("confirm_no_patient_details")
        response = post(client, TICKETS, desk.nurse_auth, body)
        assert response.status_code == 400 and "confirm_no_patient_details" in response.json()
    assert post(client, TICKETS, desk.nurse_auth, {**GOOD, "patient_id": "x"}).status_code == 400  # unknown field
    assert not SupportTicket.objects.exists()


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Her CNIC is 35202-1234567-1, please fix", "national_id_number"),
        ("ID 3520212345671 shows twice", "national_id_number"),
        ("Her CNIC 35202 1234567 1 again", "national_id_number"),  # spaces got through
        ("Patient MRN-55021 is duplicated", "patient_identifier"),
        ("mrn-55021 cannot be found", "patient_identifier"),
        ("Please call 0300 4445556 about her record", "patient_identifier"),
        ("Her login ayesha@desk.test is locked", "patient_email"),
    ],
)
def test_patient_identifiers_are_refused_and_never_echoed(client, desk, text, kind):
    response = post(client, TICKETS, desk.nurse_auth, {**GOOD, "body": text})
    assert response.status_code == 400, response.content
    body = response.json()
    assert body["code"] == "possible_patient_details" and kind in body["found"]
    raw = json.dumps(body)
    assert "55021" not in raw and "4445556" not in raw and "ayesha@" not in raw and "1234567" not in raw
    assert not SupportTicket.objects.exists()


def test_numbers_that_are_not_her_patients_are_fine(client, desk):
    # Another hospital's MRN is not this hospital's patient; a staff phone is not a patient's.
    open_ticket(client, desk.other_nurse_auth, body="Patient MRN-55021 search is slow; call me on 0512223334.")
    open_ticket(client, desk.nurse_auth, subject="Invoice 2026-11 is missing")


def test_replies_are_screened_too(client, desk):
    ticket = open_ticket(client, desk.nurse_auth)
    refused = post(client, f"{TICKETS}{ticket['id']}/messages/", desk.nurse_auth, {"body": "It is MRN-55021"})
    assert refused.status_code == 400 and refused.json()["code"] == "possible_patient_details"
    console = post(client, f"{CONSOLE}{ticket['id']}/messages/", desk.root_auth, {"body": "Send 35202-1234567-1"})
    assert console.status_code == 400
    assert SupportMessage.objects.filter(ticket_id=ticket["id"]).count() == 1


# ── Who sees what ────────────────────────────────────────────────────────────


def test_who_sees_a_request(client, desk):
    ticket = open_ticket(client, desk.nurse_auth)
    url = f"{TICKETS}{ticket['id']}/"
    assert client.get(url, **desk.nurse_auth).status_code == 200
    assert client.get(url, **desk.admin_auth).status_code == 200  # the hospital's admin sees all of it
    assert client.get(TICKETS, **desk.admin_auth).json()["count"] == 1
    # A colleague who is not an admin, another hospital, the NGO: not found.
    for headers in (desk.provider_auth, desk.other_auth, desk.ngo_admin_auth, desk.coordinator_auth):
        assert client.get(url, **headers).status_code == 404
        assert post(client, f"{url}messages/", headers, {"body": "hello"}).status_code == 404
    assert client.get(TICKETS, **desk.provider_auth).json()["count"] == 0
    # Patients and platform admins do not use this desk.
    assert client.get(TICKETS, **desk.mother_auth).status_code == 403
    assert client.get(TICKETS, **desk.root_auth).status_code == 403
    assert client.get(TICKETS).status_code == 401


def test_an_ngo_member_opens_a_request_for_the_ngo(client, desk):
    ticket = open_ticket(client, desk.coordinator_auth, category="account")
    assert ticket["tenant"] == {"kind": "ngo", "name": "Desk Foundation"}
    stored = SupportTicket.objects.get(pk=ticket["id"])
    assert (stored.organization_id, stored.ngo_id) == (None, desk.hope.ngo.pk)
    assert client.get(f"{TICKETS}{ticket['id']}/", **desk.ngo_admin_auth).status_code == 200
    assert client.get(f"{TICKETS}{ticket['id']}/", **desk.admin_auth).status_code == 404


# ── The console ──────────────────────────────────────────────────────────────


def test_the_console_answers_notes_and_closes(client, desk):
    ticket = open_ticket(client, desk.nurse_auth)
    tid = ticket["id"]
    listed = client.get(CONSOLE, {"status": "open"}, **desk.root_auth).json()
    assert listed["count"] == 1 and listed["results"][0]["tenant"]["organization_id"] == str(desk.a.org.pk)
    assert client.get(CONSOLE, {"q": ticket["reference"]}, **desk.root_auth).json()["count"] == 1
    assert client.get(CONSOLE, **desk.admin_auth).status_code == 403

    assigned = post(client, f"{CONSOLE}{tid}/assign/", desk.root_auth, {"assigned_to": str(desk.second_root.pk)})
    assert assigned.json()["assigned_to"]["email"] == "root2@desk.test"
    assert (
        post(client, f"{CONSOLE}{tid}/assign/", desk.root_auth, {"assigned_to": str(desk.nurse.pk)}).status_code == 400
    )
    assert client.get(f"{TICKETS}{tid}/", **desk.nurse_auth).json()["assigned"] is True  # never who

    note = post(
        client,
        f"{CONSOLE}{tid}/messages/",
        desk.root_auth,
        {"body": "Looks like the export worker.", "is_internal": True},
    )
    assert note.status_code == 201
    reply = post(client, f"{CONSOLE}{tid}/messages/", desk.root_auth, {"body": "Fixed; please try again."})
    assert reply.json()["status"] == "waiting_on_customer"

    mine = client.get(f"{TICKETS}{tid}/", **desk.nurse_auth).json()
    assert [m["body"] for m in mine["messages"]] == [GOOD["body"], "Fixed; please try again."]
    assert mine["messages"][1]["author_name"] == "MomCare support" and "Platform" not in json.dumps(mine)
    told = Notification.objects.filter(recipient=desk.nurse, notification_type="support_ticket_updated")
    assert told.count() == 1 and told.get().organization_id == desk.a.org.pk
    [email] = list(mail.outbox)
    assert email.to == ["nurse@desk.test"] and ticket["reference"] in email.subject
    assert "Fixed; please try again." not in email.body and SUBJECT in email.body

    answered = post(client, f"{TICKETS}{tid}/messages/", desk.nurse_auth, {"body": "Works now, thanks."})
    assert answered.json()["status"] == "waiting_on_platform"
    assert Notification.objects.filter(recipient=desk.second_root, notification_type="support_ticket_updated").exists()

    resolved = post(client, f"{CONSOLE}{tid}/status/", desk.root_auth, {"status": "resolved", "note": "confirmed"})
    assert resolved.json()["status"] == "resolved" and resolved.json()["resolved_at"]
    reopened = post(client, f"{TICKETS}{tid}/messages/", desk.nurse_auth, {"body": "It broke again."})
    assert reopened.json()["status"] == "waiting_on_platform"
    closed = post(client, f"{TICKETS}{tid}/close/", desk.nurse_auth)
    assert closed.json()["status"] == "closed"
    assert post(client, f"{TICKETS}{tid}/messages/", desk.nurse_auth, {"body": "x"}).json()["code"] == "ticket_closed"
    assert post(client, f"{CONSOLE}{tid}/messages/", desk.root_auth, {"body": "x"}).json()["code"] == "ticket_closed"
    assert (
        post(client, f"{CONSOLE}{tid}/status/", desk.root_auth, {"status": "open"}).json()["code"] == "ticket_closed"
    )

    full = client.get(f"{CONSOLE}{tid}/", **desk.root_auth).json()
    assert [m["is_internal"] for m in full["messages"]] == [False, True, False, False, False]
    actions = set(
        PlatformAuditLog.objects.filter(target_type="support_ticket", target_id=tid).values_list("action", flat=True)
    )
    assert {"support.assign", "support.note", "support.reply", "support.status"} <= actions
    assert all(BODY not in str(row.metadata) for row in PlatformAuditLog.objects.filter(target_id=tid))


def test_a_slip_is_redacted_and_the_database_allows_nothing_else(client, desk):
    ticket = open_ticket(client, desk.nurse_auth, body="Her name is Ayesha Siddiqui and she cannot log in.")
    message = SupportMessage.objects.get(ticket_id=ticket["id"])
    assert (
        post(client, f"{CONSOLE}{ticket['id']}/redact/", desk.root_auth, {"message_id": str(message.pk)}).status_code
        == 400
    )
    redacted = post(
        client,
        f"{CONSOLE}{ticket['id']}/redact/",
        desk.root_auth,
        {"message_id": str(message.pk), "reason": "A patient's name."},
    )
    assert redacted.status_code == 200 and redacted.json()["messages"][0]["redacted"] is True
    seen = client.get(f"{TICKETS}{ticket['id']}/", **desk.nurse_auth).json()["messages"][0]
    assert seen["redacted"] is True and "Siddiqui" not in seen["body"]
    again = post(
        client, f"{CONSOLE}{ticket['id']}/redact/", desk.root_auth, {"message_id": str(message.pk), "reason": "x"}
    )
    assert again.json()["code"] == "already_redacted"
    subject = post(client, f"{CONSOLE}{ticket['id']}/redact/", desk.root_auth, {"reason": "Not needed."})
    assert subject.json()["subject"] == SupportTicket.SUBJECT_REDACTED and subject.json()["subject_redacted"] is True
    with pytest.raises(Exception, match="append-only"), transaction.atomic():
        SupportMessage.objects.filter(pk=message.pk).update(body="rewritten")
    with pytest.raises(Exception, match="never deleted"), transaction.atomic():
        SupportMessage.objects.filter(pk=message.pk).delete()
    assert PlatformAuditLog.objects.filter(action="support.redact", target_id=ticket["id"]).count() == 2


# ── Fixed query counts ───────────────────────────────────────────────────────


def _count(client, path, headers) -> int:
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(path, **headers).status_code == 200
    return len(ctx.captured_queries)


def test_the_ticket_lists_have_a_fixed_query_count(client, desk):
    open_ticket(client, desk.nurse_auth)
    _count(client, TICKETS, desk.admin_auth)  # warm the per-hospital caches
    small = (_count(client, TICKETS, desk.admin_auth), _count(client, CONSOLE, desk.root_auth))
    for i in range(5):
        open_ticket(client, desk.nurse_auth, subject=f"Request number {i}")
    large = (_count(client, TICKETS, desk.admin_auth), _count(client, CONSOLE, desk.root_auth))
    assert small == large


# ── Announcements ────────────────────────────────────────────────────────────

ANNOUNCEMENTS = "/api/announcements/"
CONSOLE_ANNOUNCEMENTS = "/api/platform-admin/announcements/"


def announce(client, desk, **body):
    created = post(client, CONSOLE_ANNOUNCEMENTS, desk.root_auth, {"title": "Maintenance", "body": "Tonight.", **body})
    assert created.status_code == 201, created.content
    published = post(client, f"{CONSOLE_ANNOUNCEMENTS}{created.json()['id']}/publish/", desk.root_auth)
    assert published.status_code == 200, published.content
    return published.json()


def titles(client, headers) -> set[str]:
    return {a["title"] for a in client.get(ANNOUNCEMENTS, **headers).json()["results"]}


def test_announcements_reach_exactly_their_audience(client, desk):
    announce(client, desk, title="All hospitals", audience_portals=["hospital"])
    announce(
        client,
        desk,
        title="Admins of Desk Hospital",
        audience_portals=["hospital"],
        audience_roles=["hospital_admin"],
        organization_ids=[str(desk.a.org.pk)],
    )
    announce(client, desk, title="Mothers", audience_portals=["patient_app"], severity="warning")
    announce(client, desk, title="NGOs", audience_portals=["ngo"], ngo_ids=[str(desk.hope.ngo.pk)])
    assert titles(client, desk.admin_auth) == {"All hospitals", "Admins of Desk Hospital"}
    assert titles(client, desk.nurse_auth) == {"All hospitals"}
    assert titles(client, desk.other_auth) == {"All hospitals"}
    assert titles(client, desk.mother_auth) == {"Mothers"}
    assert titles(client, desk.coordinator_auth) == {"NGOs"}
    assert client.get(ANNOUNCEMENTS).status_code == 401


def test_dismissing_withdrawing_and_the_time_window(client, desk):
    shown = announce(client, desk, title="Dismiss me", audience_portals=["hospital"])
    later = announce(
        client,
        desk,
        title="Next week",
        audience_portals=["hospital"],
        starts_at=(timezone.now() + timedelta(days=7)).isoformat(),
    )
    assert titles(client, desk.nurse_auth) == {"Dismiss me"}
    dismissed = post(client, f"{ANNOUNCEMENTS}{shown['id']}/dismiss/", desk.nurse_auth)
    assert dismissed.status_code == 200 and dismissed.json()["dismissed"] is True
    assert post(client, f"{ANNOUNCEMENTS}{shown['id']}/dismiss/", desk.nurse_auth).status_code == 200  # idempotent
    assert titles(client, desk.nurse_auth) == set() and titles(client, desk.admin_auth) == {"Dismiss me"}
    assert post(client, f"{ANNOUNCEMENTS}{later['id']}/dismiss/", desk.nurse_auth).status_code == 404
    assert post(client, f"{ANNOUNCEMENTS}{shown['id']}/dismiss/", desk.mother_auth).status_code == 404

    withdrawn = post(client, f"{CONSOLE_ANNOUNCEMENTS}{shown['id']}/withdraw/", desk.root_auth, {"reason": "Done"})
    assert withdrawn.json()["status"] == "withdrawn"
    assert titles(client, desk.admin_auth) == set()
    detail = client.get(f"{CONSOLE_ANNOUNCEMENTS}{shown['id']}/", **desk.root_auth).json()
    assert detail["dismissed_count"] == 1
    edit = client.patch(
        f"{CONSOLE_ANNOUNCEMENTS}{shown['id']}/",
        data={"title": "x"},
        content_type="application/json",
        **desk.root_auth,
    )
    assert edit.status_code == 409
    actions = set(PlatformAuditLog.objects.filter(target_type="announcement").values_list("action", flat=True))
    assert {"announcement.create", "announcement.publish", "announcement.withdraw"} <= actions


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"audience_portals": []}, "audience_portals"),
        ({"audience_portals": ["somewhere"]}, "audience_portals"),
        ({"audience_portals": ["hospital"], "audience_roles": ["patient"]}, "audience_roles"),
        ({"audience_portals": ["patient_app"], "ngo_ids": ["00000000-0000-0000-0000-000000000001"]}, "ngo_ids"),
        (
            {"audience_portals": ["hospital"], "organization_ids": ["00000000-0000-0000-0000-000000000001"]},
            "organization_ids",
        ),
        ({"audience_portals": ["hospital"], "body": "<script>alert(1)</script>"}, "body"),
        ({"audience_portals": ["hospital"], "ends_at": "2020-01-01T00:00:00Z"}, "ends_at"),
    ],
)
def test_bad_announcements_are_refused(client, desk, body, field):
    response = post(client, CONSOLE_ANNOUNCEMENTS, desk.root_auth, {"title": "T", "body": "B", **body})
    assert response.status_code == 400 and field in response.json(), response.content
    assert not Announcement.objects.exists()


def test_announcements_are_for_the_console_to_write(client, desk):
    assert post(client, CONSOLE_ANNOUNCEMENTS, desk.admin_auth, {"title": "T", "body": "B"}).status_code == 403
    assert client.get(CONSOLE_ANNOUNCEMENTS, **desk.nurse_auth).status_code == 403


def test_a_stored_identifier_matches_however_it_is_written(client, desk):
    """Her record keeps "0300-4445556"; a ticket wrote it without the dash. Only
    the exact text matched, so it was stored."""
    from momcare_platform.core.patients.models import Patient  # noqa: PLC0415

    Patient.objects.filter(mrn="MRN-55021").update(phone="0300-4445556")
    response = post(client, TICKETS, desk.nurse_auth, {**GOOD, "body": "Please call 03004445556 about it"})
    assert response.status_code == 400, response.content
    assert "patient_identifier" in response.json()["found"]


def test_a_redaction_on_a_stale_copy_is_a_409_not_the_triggers_500(client, desk):
    """Two redactions at once: the second's copy still read 'not redacted',
    and its UPDATE hit the message trigger (InternalError, a 500)."""
    from momcare_platform.core.support import services as support_services  # noqa: PLC0415

    ticket = open_ticket(client, desk.nurse_auth, body="Her name is Ayesha Siddiqui and she cannot log in.")
    message = SupportMessage.objects.get(ticket_id=ticket["id"])
    stale = SupportMessage.objects.get(pk=message.pk)
    first = post(
        client, f"{CONSOLE}{ticket['id']}/redact/", desk.root_auth, {"message_id": str(message.pk), "reason": "Name."}
    )
    assert first.status_code == 200

    with pytest.raises(support_services.SupportRefused):
        support_services.redact(stale.ticket, by=desk.root, reason="Name.", message=stale)
