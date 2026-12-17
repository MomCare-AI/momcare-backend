"""Review batch 51: the support desk's patient-details screen and redaction.

* A national ID with up to three characters between its groups, or an
  invisible character inside it, or typed in Arabic-Indic digits, is refused.
* A patient's phone matches whatever country-code form either side used.
* A ticket's subject is redacted once (a second call replaced the first's
  time and wrote a second audit row).
"""

from __future__ import annotations

import pytest

from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.support import phi
from momcare_platform.core.support.tests.test_phase20_support import (  # noqa: F401 - fixture
    CONSOLE,
    GOOD,
    TICKETS,
    desk,
    open_ticket,
    post,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "text",
    [
        "CNIC 35202 - 1234567 - 1 please",
        "CNIC 35202​1234567​1 please",
        "CNIC 35202­-1234567-1 please",
        "CNIC ٣٥٢٠٢-١٢٣٤٥٦٧-١ please",
    ],
)
def test_a_national_id_is_refused_however_it_is_spaced_or_typed(text):
    with pytest.raises(phi.PatientDetailsFound) as found:
        phi.screen([text])
    assert "national_id_number" in found.value.kinds


def test_an_ordinary_ticket_still_passes():
    phi.screen(["Since version 3.2.1 the list shows 12 - 15 items, then 2026 - 12 - 17."])


def test_her_phone_matches_with_or_without_the_country_code(client, desk):  # noqa: F811
    from momcare_platform.core.patients.models import Patient  # noqa: PLC0415

    Patient.objects.filter(mrn="MRN-55021").update(phone="+92 300 4445556")
    response = post(client, TICKETS, desk.nurse_auth, {**GOOD, "body": "Please call 0300 4445556 about it"})
    assert response.status_code == 400, response.content
    assert "patient_identifier" in response.json()["found"]


def test_a_subject_is_redacted_once(client, desk):  # noqa: F811
    ticket = open_ticket(client, desk.nurse_auth)
    first = post(client, f"{CONSOLE}{ticket['id']}/redact/", desk.root_auth, {"reason": "Not needed."})
    assert first.status_code == 200
    again = post(client, f"{CONSOLE}{ticket['id']}/redact/", desk.root_auth, {"reason": "Again."})
    assert again.status_code == 409 and again.json()["code"] == "already_redacted"
    assert PlatformAuditLog.objects.filter(target_id=ticket["id"], action="support.redact").count() == 1
