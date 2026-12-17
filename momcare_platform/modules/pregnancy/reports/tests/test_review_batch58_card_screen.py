"""Review batch 58: the antenatal card never prints that a depression screen was
done -- screening detail hidden from non-clinicians, and any staff may print."""

from __future__ import annotations

import pytest

from momcare_platform.modules.pregnancy.delivery.tests.conftest import post
from momcare_platform.modules.pregnancy.reports.tests.test_phase18_printouts import pdf_text, printouts_url

pytestmark = pytest.mark.django_db


def test_the_card_has_no_depression_screen_row(client, clinic):
    done = post(
        client,
        f"/api/pregnancies/{clinic.pregnancy.pk}/reminders/epds_screen/actions/",
        clinic.provider_auth,
        {"action": "done"},
    )
    assert done.status_code == 201, done.content
    response = post(client, printouts_url(clinic.pregnancy), clinic.admin_auth, {"kind": "antenatal_card"})
    assert response.status_code == 202, response.content
    text = pdf_text(client, response.json())
    assert "Antenatal card" in text
    assert "Depression" not in text and "EPDS" not in text and "PHQ" not in text
