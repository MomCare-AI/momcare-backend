"""Phase 7: alert notifications and emails with the P1 safeguards, the family
"I am with her" link, and her alert history.

Emails are sent after the commit, so each test that expects one runs the
producer inside ``django_capture_on_commit_callbacks(execute=True)``.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta

import pytest
from django.conf import settings
from django.core import mail
from django.utils import timezone

from momcare_platform.core.notifications.models import EmailOutbox, Notification, NotificationPreference
from momcare_platform.core.patients.consents import record_consent
from momcare_platform.core.patients.models import CONSENT_FAMILY_ALERTS, CONSENT_VIA_STAFF
from momcare_platform.core.patients.services import onboard_patient
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.alerts.services import escalate_due_alerts
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db

PRESENCE = "/api/public/acknowledge-presence/"
MY_ALERTS = "/api/my-alerts/"
PATIENT_PASSWORD = "MotherPass!2026"

# The same High combination the alert tests use (systolic 185 >= 160).
HIGH = {
    "systolic_bp": 185,
    "diastolic_bp": 125,
    "heart_rate": 130,
    "body_temp_f": 103.0,
    "hemoglobin": 6.0,
    "blood_glucose": 250,
    "stress_score": 9,
    "phys_activity_score": 1,
}
MEDIUM = {
    "systolic_bp": 138,
    "diastolic_bp": 88,
    "heart_rate": 95,
    "body_temp_f": 98.6,
    "hemoglobin": 10.5,
    "blood_glucose": 110,
    "stress_score": 5,
    "phys_activity_score": 4,
}

# What must never appear in an email: her surname, record numbers, her phone,
# the measured values (as whole numbers: a UUID in a link may contain "185").
PHI = ["Siddiqui", "MRN-7781", "61101-1234567-1", "03001112223", "mmHg", "mg/dL", "g/dL"]
VALUES = [r"\b185\b", r"\b125\b", r"\b250\b", r"\b130\b", r"\b103\b"]


def assert_no_phi(*texts, extra=()):
    for text in texts:
        for item in [*PHI, *extra]:
            assert item not in text, item
        for pattern in VALUES:
            assert not re.search(pattern, text), pattern


@pytest.fixture(autouse=True)
def emails_on(settings):
    settings.MOMCARE_ALERT_EMAILS_ENABLED = True
    settings.MOMCARE_TEST_INBOX = ""
    settings.FRONTEND_URL = "https://portal.example.test"


@pytest.fixture
def world(make_hospital, make_staff):
    hospital = make_hospital("Phase Seven Hospital")
    doctor = make_staff(hospital.org, settings.ROLE_PROVIDER, email="doctor@phase7.test")
    doctor.first_name, doctor.last_name, doctor.phone = "Sana", "Malik", "03005550001"
    doctor.save(update_fields=["first_name", "last_name", "phone"])
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, email="nurse@phase7.test")
    mother = User.objects.create_user(
        email="ayesha@phase7.test",
        password=PATIENT_PASSWORD,
        first_name="Ayesha",
        last_name="Siddiqui",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
        organization=hospital.org,
    )
    patient = onboard_patient(
        organization=hospital.org,
        patient_data={
            "first_name": "Ayesha",
            "last_name": "Siddiqui",
            "mrn": "MRN-7781",
            "national_id": "61101-1234567-1",
            "phone": "03001112223",
        },
        pregnancy_data={"edd": timezone.localdate() + timedelta(days=90)},
        emergency_contacts=[
            {"name": "Bilal Ahmed", "relation": "Husband", "phone": "03007654321", "email": "bilal@family.test"},
            {"name": "Rukhsana Bibi", "relation": "Mother", "phone": "03007654322", "email": ""},
        ],
    )
    patient.user = mother
    patient.save(update_fields=["user"])
    pregnancy = patient.current_pregnancy
    pregnancy.provider = doctor.staff
    pregnancy.save(update_fields=["provider"])
    world = type("World", (), {})()
    world.hospital, world.doctor, world.nurse, world.mother = hospital, doctor, nurse, mother
    world.patient, world.pregnancy = patient, pregnancy
    return world


def consent(world):
    record_consent(
        purpose=CONSENT_FAMILY_ALERTS,
        status="granted",
        patient=world.patient,
        recorded_by=world.doctor,
        recorded_via=CONSENT_VIA_STAFF,
    )


_minutes = iter(range(0, 10_000, 5))


def reading(world, values):
    # Forward in clinical time, five minutes apart, like band windows.
    at = timezone.now() - timedelta(days=1) + timedelta(minutes=next(_minutes))
    return VitalReading.objects.create(
        pregnancy=world.pregnancy, source=VitalReading.SOURCE_MANUAL, recorded_at=at, **values
    )


def raise_high(world, capture):
    with capture(execute=True):
        reading(world, HIGH)
    return Alert.objects.get(pregnancy=world.pregnancy)


def sent_to(address):
    return [m for m in mail.outbox if address in m.to]


def family_link(message) -> str:
    line = next(line for line in message.body.splitlines() if "i-am-with-her?token=" in line)
    return line.split("token=", 1)[1].strip()


# ── Staff: in-app and email ──────────────────────────────────────────────────


def test_a_high_alert_notifies_and_emails_the_assigned_doctor(world, django_capture_on_commit_callbacks):
    alert = raise_high(world, django_capture_on_commit_callbacks)

    note = Notification.objects.get(recipient=world.doctor)
    assert note.notification_type == Notification.TYPE_ALERT_RAISED
    assert note.target == {"kind": "alert", "id": str(alert.id)}
    assert "Ayesha Siddiqui" in note.message  # in the portal, behind sign-in
    [email] = sent_to(world.doctor.email)
    assert email.subject == "MomCare: High alert needs attention"
    assert f"https://portal.example.test/alerts/{alert.id}" in email.body
    row = EmailOutbox.objects.get(recipient_user=world.doctor)
    assert (row.status, row.critical, row.reason, row.body) == ("sent", True, "raised", "")


def test_the_staff_email_carries_no_patient_details(world, django_capture_on_commit_callbacks):
    raise_high(world, django_capture_on_commit_callbacks)
    [email] = sent_to(world.doctor.email)
    assert_no_phi(email.body, email.subject, extra=["Ayesha"])
    assert "Her blood pressure was higher than the safe range." in email.body


def test_one_email_per_alert_per_recipient(world, django_capture_on_commit_callbacks):
    """Worsening and escalation re-notify in the portal but do not email the
    same person about the same alert twice (P1 cooldown)."""
    alert = raise_high(world, django_capture_on_commit_callbacks)
    with django_capture_on_commit_callbacks(execute=True):
        escalate_due_alerts(now=alert.raised_at + timedelta(minutes=6))  # tier 2: doctor, nurse

    assert len(sent_to(world.doctor.email)) == 1
    assert len(sent_to(world.nurse.email)) == 1
    statuses = dict(
        EmailOutbox.objects.filter(recipient_user=world.doctor).values_list("reason", "status").order_by("created_at")
    )
    assert statuses == {"raised": "sent", "escalated": "skipped_cooldown"}
    assert Notification.objects.filter(recipient=world.doctor, notification_type="alert_escalated").exists()


def test_the_cooldown_is_held_by_the_database_too(world, django_capture_on_commit_callbacks):
    """Belt and braces: a second queued/sent row for the same key is refused."""
    from django.db import IntegrityError, transaction  # noqa: PLC0415

    raise_high(world, django_capture_on_commit_callbacks)
    sent = EmailOutbox.objects.get(recipient_user=world.doctor, status="sent")
    with pytest.raises(IntegrityError), transaction.atomic():
        EmailOutbox.objects.create(
            organization=world.hospital.org,
            target_kind="alert",
            target_id=sent.target_id,
            audience="staff",
            dedupe_key=sent.dedupe_key,
            status="queued",
        )


def test_switched_off_nothing_leaves_but_the_outbox_says_why(world, settings, django_capture_on_commit_callbacks):
    settings.MOMCARE_ALERT_EMAILS_ENABLED = False
    consent(world)
    raise_high(world, django_capture_on_commit_callbacks)

    assert mail.outbox == []
    assert set(EmailOutbox.objects.filter(audience="staff").values_list("status", flat=True)) == {"skipped_disabled"}
    assert Notification.objects.filter(recipient=world.doctor).exists()  # in-app is always on


def test_outside_production_a_real_backend_needs_a_test_inbox(world, settings, django_capture_on_commit_callbacks):
    """P1: a test server with a real mail backend and no test inbox would reach
    real clinicians and families, so it sends nothing."""
    settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    raise_high(world, django_capture_on_commit_callbacks)
    row = EmailOutbox.objects.get(recipient_user=world.doctor)
    assert row.status == "skipped_disabled" and "test inbox" in row.detail


def test_every_email_goes_to_the_test_inbox_when_one_is_set(world, settings, django_capture_on_commit_callbacks):
    settings.MOMCARE_TEST_INBOX = "inbox@momcare-test.example"
    consent(world)
    raise_high(world, django_capture_on_commit_callbacks)

    assert {address for m in mail.outbox for address in m.to} == {"inbox@momcare-test.example"}
    assert sent_to(world.doctor.email) == []
    staff_row = EmailOutbox.objects.get(recipient_user=world.doctor)
    assert (staff_row.to_email, staff_row.delivered_to) == (world.doctor.email, "inbox@momcare-test.example")
    assert any(world.doctor.email in m.body for m in mail.outbox)  # says who it was for


def test_other_emails_are_redirected_too(settings):
    """P1: "every email" -- an invitation or reset as much as an alert."""
    from momcare_platform.core.common.mail import deliver_now  # noqa: PLC0415

    settings.MOMCARE_TEST_INBOX = "inbox@momcare-test.example"
    deliver_now("Reset your MomCare password", "Body.", "someone@hospital.test")
    assert mail.outbox[-1].to == ["inbox@momcare-test.example"]
    assert "someone@hospital.test" in mail.outbox[-1].body


def test_a_medium_alert_is_in_app_only_until_it_escalates(world, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        reading(world, MEDIUM)
    alert = Alert.objects.get(pregnancy=world.pregnancy)
    assert alert.level == "medium"
    assert Notification.objects.filter(recipient=world.doctor).exists()
    assert not EmailOutbox.objects.exists() and mail.outbox == []

    NotificationPreference.objects.create(user=world.nurse, email_non_critical=False)
    with django_capture_on_commit_callbacks(execute=True):
        escalate_due_alerts(now=alert.raised_at + timedelta(minutes=61))

    doctor_row = EmailOutbox.objects.get(recipient_user=world.doctor)
    nurse_row = EmailOutbox.objects.get(recipient_user=world.nurse)
    assert (doctor_row.status, doctor_row.critical) == ("sent", False)
    assert nurse_row.status == "skipped_muted"  # non-critical, muted by her
    assert sent_to(world.nurse.email) == []


def test_a_medium_alert_that_escalated_and_then_worsens_still_sends_the_high_email(
    world, django_capture_on_commit_callbacks
):
    """Review batch 44: the non-critical escalation email took the one dedupe
    key, so when the same alert worsened to High the doctor's High email (the
    one that cannot be muted) was skipped as a cooldown."""
    with django_capture_on_commit_callbacks(execute=True):
        reading(world, MEDIUM)
    alert = Alert.objects.get(pregnancy=world.pregnancy)
    with django_capture_on_commit_callbacks(execute=True):
        escalate_due_alerts(now=alert.raised_at + timedelta(minutes=61))
    assert EmailOutbox.objects.get(recipient_user=world.doctor).critical is False

    with django_capture_on_commit_callbacks(execute=True):
        reading(world, HIGH)
    alert.refresh_from_db()
    assert alert.level == "high"
    critical = EmailOutbox.objects.filter(recipient_user=world.doctor, critical=True)
    assert [row.status for row in critical] == ["sent"]


def test_muting_never_silences_a_high_alert(world, django_capture_on_commit_callbacks):
    NotificationPreference.objects.create(user=world.doctor, email_non_critical=False)
    raise_high(world, django_capture_on_commit_callbacks)
    assert EmailOutbox.objects.get(recipient_user=world.doctor).status == "sent"


def test_the_alert_detail_shows_every_email_decision(client, auth, world, django_capture_on_commit_callbacks):
    consent(world)
    alert = raise_high(world, django_capture_on_commit_callbacks)

    body = client.get(f"/api/alerts/{alert.id}/", **auth(world.doctor.email)).json()

    deliveries = {(d["audience"], d["recipient_label"]): d for d in body["email_deliveries"]}
    assert deliveries[("staff", "Sana Malik")]["status"] == "sent"
    assert deliveries[("family", "Bilal Ahmed (Husband)")]["status"] == "sent"
    assert deliveries[("family", "Rukhsana Bibi (Mother)")]["status"] == "skipped_no_address"
    assert all("body" not in d and "to_email" not in d for d in body["email_deliveries"])


# ── Family ────────────────────────────────────────────────────────────────────


def test_family_is_emailed_only_with_her_consent(world, django_capture_on_commit_callbacks):
    raise_high(world, django_capture_on_commit_callbacks)
    assert sent_to("bilal@family.test") == []
    row = EmailOutbox.objects.get(audience="family", recipient_contact__name="Bilal Ahmed")
    assert row.status == "skipped_no_consent"


def test_the_family_email_holds_the_agreed_text_only(world, django_capture_on_commit_callbacks):
    consent(world)
    raise_high(world, django_capture_on_commit_callbacks)

    [email] = sent_to("bilal@family.test")
    assert email.subject == "MomCare: Ayesha may need you"
    assert "Hello Bilal Ahmed" in email.body
    assert "Her blood pressure was higher than the safe range." in email.body
    assert "Please contact her, or her care team, as soon as you can." in email.body
    assert "Dr Sana Malik: 03005550001" in email.body
    assert "https://portal.example.test/i-am-with-her?token=" in email.body
    assert_no_phi(email.body, email.subject)


def test_family_gets_one_email_per_high_alert(world, django_capture_on_commit_callbacks):
    consent(world)
    alert = raise_high(world, django_capture_on_commit_callbacks)
    with django_capture_on_commit_callbacks(execute=True):
        reading(world, HIGH)
        escalate_due_alerts(now=alert.raised_at + timedelta(minutes=20))
    assert len(sent_to("bilal@family.test")) == 1


def test_the_presence_link_works_once(client, world, django_capture_on_commit_callbacks):
    consent(world)
    alert = raise_high(world, django_capture_on_commit_callbacks)
    token = family_link(sent_to("bilal@family.test")[0])

    looked = client.get(PRESENCE, {"token": token})
    assert looked.status_code == 200
    assert looked.json() == {
        "status": "valid",
        "patient_first_name": "Ayesha",
        "hospital_name": "Phase Seven Hospital",
        "contact_name": "Bilal Ahmed",
    }
    # Looking never uses it (mail scanners open links on their own).
    assert client.get(PRESENCE, {"token": token}).status_code == 200

    used = client.post(PRESENCE, data=json.dumps({"token": token}), content_type="application/json")
    assert used.status_code == 200 and used.json()["status"] == "confirmed"
    event = AlertEvent.objects.get(alert=alert, kind=AlertEvent.KIND_FAMILY_PRESENT)
    assert "Bilal Ahmed (Husband)" in event.detail and event.actor is None

    again = client.post(PRESENCE, data=json.dumps({"token": token}), content_type="application/json")
    assert again.status_code == 409
    assert AlertEvent.objects.filter(alert=alert, kind=AlertEvent.KIND_FAMILY_PRESENT).count() == 1
    assert client.get(PRESENCE, {"token": token}).status_code == 409


def test_the_presence_link_expires(client, world, settings, django_capture_on_commit_callbacks):
    consent(world)
    raise_high(world, django_capture_on_commit_callbacks)
    token = family_link(sent_to("bilal@family.test")[0])

    settings.MOMCARE_PRESENCE_LINK_HOURS = 0
    response = client.post(PRESENCE, data=json.dumps({"token": token}), content_type="application/json")

    assert response.status_code == 410
    assert not AlertEvent.objects.filter(kind=AlertEvent.KIND_FAMILY_PRESENT).exists()


def test_a_forged_or_skipped_link_is_not_found(client, world, django_capture_on_commit_callbacks):
    from momcare_platform.core.notifications.outbox import presence_token  # noqa: PLC0415

    consent(world)
    raise_high(world, django_capture_on_commit_callbacks)
    token = family_link(sent_to("bilal@family.test")[0])
    skipped = EmailOutbox.objects.get(status="skipped_no_address")

    for bad in (token[:-2] + "xx", "not-a-token", presence_token(skipped)):
        response = client.post(PRESENCE, data=json.dumps({"token": bad}), content_type="application/json")
        assert response.status_code == 404, bad


# ── Her alert history (MC-012) ───────────────────────────────────────────────


def test_she_sees_her_alerts_in_plain_words(client, auth, world, django_capture_on_commit_callbacks):
    alert = raise_high(world, django_capture_on_commit_callbacks)
    client.post(f"/api/alerts/{alert.id}/acknowledge/", **auth(world.doctor.email))

    body = client.get(MY_ALERTS, **auth(world.mother.email, PATIENT_PASSWORD)).json()

    [row] = body["results"]
    assert row["id"] == str(alert.id) and row["status"] == "acknowledged"
    assert row["status_text"] == "Your care team is looking into it."
    assert "Your blood pressure was higher than the safe range." in row["reasons"]
    assert set(row) == {"id", "raised_at", "level", "status", "status_text", "reasons", "resolved_at"}
    dumped = json.dumps(body)
    for internal in ("Sana", "tier", ">= 160", "mmHg", "rule"):
        assert internal not in dumped, internal
    assert not re.search(r"\b185\b", dumped)


def test_she_never_sees_another_womans_alerts(client, auth, world, make_hospital, django_capture_on_commit_callbacks):
    raise_high(world, django_capture_on_commit_callbacks)
    other = User.objects.create_user(
        email="other@phase7.test",
        password=PATIENT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
        organization=world.hospital.org,
    )
    assert client.get(MY_ALERTS, **auth(other.email, PATIENT_PASSWORD)).json()["count"] == 0
    assert client.get(MY_ALERTS, **auth(world.doctor.email)).status_code == 403
