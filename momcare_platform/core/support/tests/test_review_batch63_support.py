"""Review batch 63: the support desk.

* A patient's phone or MRN written with dots, an en dash, a space or in
  another letter case is still refused.
* A requester's reply reaches every platform admin when the assignee has been
  deactivated since taking the ticket.
* A requester who has moved to another hospital is not sent the ticket's reply.
"""

from __future__ import annotations

import pytest
from django.core import mail

from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import Patient
from momcare_platform.core.support import phi
from momcare_platform.core.support.tests.test_phase20_support import (  # noqa: F401 - fixture
    CONSOLE,
    TICKETS,
    desk,
    open_ticket,
    post,
)
from momcare_platform.core.users.models import User

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "text",
    [
        "Please call 0300.444.5556",
        "Please call 300.444.5556",
        "Please call 0300\u20134445556",
        "Patient MRN\u201355021",
        "Patient MRN 55021",
    ],
)
def test_her_phone_or_mrn_is_refused_however_it_is_written(desk, text):  # noqa: F811
    Patient.objects.filter(mrn="MRN-55021").update(phone="+92 300 4445556")
    with pytest.raises(phi.PatientDetailsFound) as found:
        phi.screen([text], organization_id=desk.a.org.pk)
    assert found.value.kinds == ["patient_identifier"]


def test_an_mrn_is_matched_in_any_letter_case(desk):  # noqa: F811
    Patient.objects.filter(mrn="MRN-55021").update(mrn="Kh-55021")
    with pytest.raises(phi.PatientDetailsFound):
        phi.screen(["Patient KH-55021 is duplicated"], organization_id=desk.a.org.pk)


def test_an_ordinary_ticket_still_passes_with_dashes_and_dots(desk):  # noqa: F811
    phi.screen(
        ["Since version 3.2.1 the list shows 12\u201315 items on page 2; build 2026.12.17 at 09:30."],
        organization_id=desk.a.org.pk,
    )


def test_a_reply_reaches_every_admin_when_the_assignee_has_left(client, desk):  # noqa: F811
    ticket = open_ticket(client, desk.nurse_auth)
    tid = ticket["id"]
    assert (
        post(client, f"{CONSOLE}{tid}/assign/", desk.root_auth, {"assigned_to": str(desk.second_root.pk)}).status_code
        == 200
    )
    User.objects.filter(pk=desk.second_root.pk).update(is_active=False)
    Notification.objects.all().delete()
    assert post(client, f"{TICKETS}{tid}/messages/", desk.nurse_auth, {"body": "Still broken."}).status_code == 201
    told = set(
        Notification.objects.filter(notification_type="support_ticket_updated").values_list("recipient_id", flat=True)
    )
    assert told == {desk.root.pk}


def test_a_requester_who_moved_hospital_is_not_sent_the_reply(client, desk):  # noqa: F811
    ticket = open_ticket(client, desk.nurse_auth)
    User.objects.filter(pk=desk.nurse.pk).update(organization=desk.b.org)
    Notification.objects.all().delete()
    mail.outbox.clear()
    reply = post(client, f"{CONSOLE}{ticket['id']}/messages/", desk.root_auth, {"body": "Fixed; please try again."})
    assert reply.status_code == 201, reply.content
    assert not Notification.objects.filter(recipient=desk.nurse).exists()
    assert not [m for m in mail.outbox if "nurse@desk.test" in m.to]
