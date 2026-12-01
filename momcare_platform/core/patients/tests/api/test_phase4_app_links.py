"""Phase 4: patient emails open the app (MOMCARE_MOBILE_APP_LINK_BASE); staff
emails keep the web link."""

from __future__ import annotations

import json

import pytest
from django.core import mail

from momcare_platform.core.patients.tests.conftest import code_from_email

pytestmark = pytest.mark.django_db


def post(client, url, body=None, **headers):
    return client.post(url, data=json.dumps(body or {}), content_type="application/json", **headers)


# ── App links in patient emails ──────────────────────────────────────────────


def test_a_patient_reset_email_opens_the_app_and_staff_keep_the_web_link(
    client, make_hospital, make_staff, registered_patient, settings
):
    settings.MOMCARE_MOBILE_APP_LINK_BASE = "momcare://"
    hospital = make_hospital("Link Hospital")
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@links.test")
    registered_patient("linkmother@example.test")

    post(client, "/api/auth/forgot-password/", {"email": "linkmother@example.test"})
    patient_mail = mail.outbox[-1].body
    post(client, "/api/auth/forgot-password/", {"email": nurse.email})
    staff_mail = mail.outbox[-1].body

    assert "momcare://reset-password?uid=" in patient_mail
    assert f"{settings.FRONTEND_URL.rstrip('/')}/reset-password/" in patient_mail, "web fallback kept"
    assert "momcare://" not in staff_mail
    assert f"{settings.FRONTEND_URL.rstrip('/')}/reset-password/" in staff_mail


def test_the_verification_email_carries_an_app_link(client, settings):
    from momcare_platform.core.patients.tests.conftest import REGISTER  # noqa: PLC0415

    settings.MOMCARE_MOBILE_APP_LINK_BASE = "https://momcare.solutions/app/"
    post(
        client,
        REGISTER,
        {
            "email": "linkverify@example.test",
            "password": "HerOwnPick!2026",
            "first_name": "Sana",
            "last_name": "Khan",
            "address_line1": "House 12, Street 4",
            "address_line2": "F-7",
            "city": "Islamabad",
            "state": "ICT",
            "postal_code": "44000",
            "country": "Pakistan",
        },
    )
    body = mail.outbox[-1].body
    code = code_from_email(mail.outbox[-1])

    assert f"https://momcare.solutions/app/verify-email?email=linkverify%40example.test&code={code}" in body


def test_app_links_can_be_switched_off(client, make_hospital, registered_patient, settings):
    settings.MOMCARE_MOBILE_APP_LINK_BASE = ""
    registered_patient("nolink@example.test")
    post(client, "/api/auth/forgot-password/", {"email": "nolink@example.test"})
    assert "momcare://" not in mail.outbox[-1].body
