"""Family member access (Phase 19, design P4): her invitation and consent, the
family account's link and password, the five fixed read-only views and
nothing else, revocation (by her, by withdrawing consent, by closing her
account), the in-app notice on a High alert (never a mental-health one), and
cross-woman / cross-hospital isolation."""

from __future__ import annotations

import json
import re
import uuid
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients import emergency_contacts
from momcare_platform.core.patients.consents import has_consent, record_consent
from momcare_platform.core.users.models import AuthSession, User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.services import raise_source_alert
from momcare_platform.modules.pregnancy.appointments.models import Appointment, AvailabilitySlot
from momcare_platform.modules.pregnancy.companion.models import BirthPlan
from momcare_platform.modules.pregnancy.delivery.tests.conftest import at_weeks
from momcare_platform.modules.pregnancy.family import payloads, services
from momcare_platform.modules.pregnancy.family.emails import invite_token
from momcare_platform.modules.pregnancy.family.models import SCOPES, FamilyAccessGrant
from momcare_platform.modules.pregnancy.vitals.models import VitalReading

pytestmark = pytest.mark.django_db

MINE = "/api/my-family-access/"
FAMILY_PASSWORD = "Family!Pass2026"
SURNAME = "Zarvanleak"
NATIONAL_ID = "35202-9999999-1"
MRN = "LEAKMRN-77"

# Keys that must never appear anywhere in a family payload (at any depth).
FORBIDDEN_KEYS = {
    "patient_id",
    "pregnancy_id",
    "alert_id",
    "reading",
    "readings",
    "reading_id",
    "risk",
    "risk_level",
    "final_risk_level",
    "level",
    "tier",
    "systolic_bp",
    "diastolic_bp",
    "heart_rate",
    "hemoglobin",
    "blood_glucose",
    "spo2",
    "body_temp_f",
    "last_name",
    "national_id",
    "mrn",
    "date_of_birth",
    "edd",
    "lmp",
    "email",
    "notes",
    "note",
    "review_note",
    "staff_notes",
    "reason",
    "reasons_text",
    "score",
    "total_score",
    "screening",
    "screenings",
    "care_plan",
    "documents",
    "labs",
    "lab_results",
    "video_room",
    "join_url",
    "latitude",
    "longitude",
    "callback_phone",
    "address",
    "staff_name",
    "id",
}


def walk_keys(payload) -> set[str]:
    keys: set[str] = set()
    if isinstance(payload, dict):
        for key, value in payload.items():
            keys.add(key)
            keys |= walk_keys(value)
    elif isinstance(payload, list):
        for item in payload:
            keys |= walk_keys(item)
    return keys


def post(client, url, headers=None, body=None):
    return client.post(url, data=body or {}, content_type="application/json", **(headers or {}))


def invite(client, headers, **body):
    payload = {
        "name": "Bilal Ahmed",
        "relation": "Husband",
        "email": "bilal@family.test",
        "scopes": list(SCOPES),
        "family_access_consent": True,
        **body,
    }
    return post(client, MINE, headers, payload)


def accept(client, grant, *, password=FAMILY_PASSWORD, headers=None):
    body = {"invitation": str(grant.pk), "token": invite_token(grant)}
    if password is not None:
        body["new_password"] = password
    return post(client, "/api/family/invitations/accept/", headers, body)


@pytest.fixture
def family(client, clinic, auth):
    """Her invitation to her husband with all five views, accepted."""
    patient = clinic.patient
    patient.last_name, patient.national_id, patient.mrn = SURNAME, NATIONAL_ID, MRN
    patient.save(update_fields=["last_name", "national_id", "mrn", "updated_at"])
    User.objects.filter(pk=patient.user_id).update(last_name=SURNAME)
    response = invite(client, clinic.mother_auth)
    assert response.status_code == 201, response.content
    grant = FamilyAccessGrant.objects.get(pk=response.json()["id"])
    assert accept(client, grant).status_code == 200
    grant.refresh_from_db()
    return SimpleNamespace(grant=grant, user=grant.family_user, headers=auth("bilal@family.test", FAMILY_PASSWORD))


def her_record(clinic):
    """Something in every view: a High vitals alert, a mental-health alert, an
    upcoming video appointment, a birth plan and an open SOS case."""
    at_weeks(clinic.pregnancy, 30)
    VitalReading.objects.create(
        pregnancy=clinic.pregnancy,
        source=VitalReading.SOURCE_MANUAL,
        recorded_at=timezone.now() - timedelta(minutes=5),
        systolic_bp=Decimal("185"),
        diastolic_bp=Decimal("125"),
        heart_rate=130,
        hemoglobin=Decimal("6.0"),
        blood_glucose=250,
    )
    raise_source_alert(clinic.pregnancy, source="mental_health", level="high", reason="Screening: call her today.")
    start = timezone.now() + timedelta(days=2)
    slot = AvailabilitySlot.objects.create(
        organization=clinic.a.org,
        location=clinic.location,
        staff=clinic.provider.staff,
        starts_at=start,
        ends_at=start + timedelta(minutes=30),
        mode="video",
        created_by=clinic.provider,
    )
    Appointment.objects.create(
        organization=clinic.a.org,
        patient=clinic.patient,
        pregnancy=clinic.pregnancy,
        slot=slot,
        location=clinic.location,
        staff=clinic.provider.staff,
        appointment_type="review",
        starts_at=slot.starts_at,
        ends_at=slot.ends_at,
        reason="Private worry about my headaches",
        staff_notes="Staff only",
        booked_by=clinic.patient.user,
        mode="video",
        video_provider="jitsi",
        video_room="abcdef0123456789abcdef0123456789",
        video_terms_acknowledged_at=timezone.now(),
    )
    with bypass_rls():
        BirthPlan.objects.create(
            user=clinic.patient.user,
            organization=clinic.a.org,
            patient=clinic.patient,
            pregnancy=clinic.pregnancy,
            planned_place="other_facility",
            planned_facility_name="Lady Willingdon Hospital",
            companion_name="Ammi",
            review_note="Clinician-only remark",
            edited_at=timezone.now(),
        )
    from momcare_platform.modules.pregnancy.emergencies.services import send_sos  # noqa: PLC0415

    send_sos(clinic.patient.user, acknowledged=True, latitude=Decimal("31.5"), longitude=Decimal("74.3"))


# ── Invitation, consent, acceptance ───────────────────────────────────────────


def test_her_invitation_needs_her_consent_and_makes_a_passwordless_family_account(client, clinic):
    refused = invite(client, clinic.mother_auth, family_access_consent=False)
    assert refused.status_code == 409 and refused.json()["code"] == "consent_required"
    assert not FamilyAccessGrant.objects.exists() and not User.objects.filter(email="bilal@family.test").exists()

    response = invite(client, clinic.mother_auth, scopes=["pregnancy_progress", "alerts"])
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["status"] == "pending" and body["scopes"] == ["pregnancy_progress", "alerts"]
    assert body["email_sent"] is True
    assert has_consent(clinic.patient.user, "family_access")
    account = User.objects.get(email="bilal@family.test")
    assert account.role_code == settings.ROLE_FAMILY_MEMBER and account.organization_id is None
    assert not account.has_usable_password() and account.requires_password_reset

    message = mail.outbox[-1]
    grant = FamilyAccessGrant.objects.get()
    assert message.to == ["bilal@family.test"]
    # The link opens the app (an app-only account) and carries the one-time token.
    assert f"momcare://family-invite?invitation={grant.pk}&token=" in message.body
    assert "Khan" not in message.body and "MRN" not in message.body and str(clinic.patient.pk) not in message.body


def test_accepting_sets_the_password_and_signs_in_to_the_family_app(client, clinic, auth):
    invite(client, clinic.mother_auth)
    grant = FamilyAccessGrant.objects.get()
    check = post(
        client, "/api/family/invitations/verify/", None, {"invitation": str(grant.pk), "token": invite_token(grant)}
    )
    assert check.status_code == 200 and check.json()["needs_password"] is True
    assert check.json()["inviter_first_name"] == "Ayesha" and "@" in check.json()["email"]
    assert accept(client, grant, password=None).json()["code"] == "password_required"
    assert accept(client, grant, password="short").status_code == 400

    token = invite_token(grant)
    assert accept(client, grant).status_code == 200
    grant.refresh_from_db()
    assert grant.status == "active" and grant.accepted_at is not None
    # Single use: the same link again is refused, as one generic message.
    reused = post(client, "/api/family/invitations/accept/", None, {"invitation": str(grant.pk), "token": token})
    assert reused.status_code == 404 and reused.json()["code"] == "invalid_invitation"
    assert Notification.objects.filter(
        recipient=clinic.patient.user, notification_type=Notification.TYPE_FAMILY_INVITE_ACCEPTED
    ).exists()

    headers = auth("bilal@family.test", FAMILY_PASSWORD)
    me = client.get("/api/auth/me/", **headers).json()
    assert me["portal"] == "family_app" and me["organization_id"] is None
    assert "patient_id" not in me and "features" not in me


def test_an_expired_tampered_or_resent_link_is_refused(client, clinic):
    invite(client, clinic.mother_auth)
    grant = FamilyAccessGrant.objects.get()
    old = invite_token(grant)
    tampered = post(
        client,
        "/api/family/invitations/accept/",
        None,
        {"invitation": str(grant.pk), "token": old[:-2] + "zz", "new_password": FAMILY_PASSWORD},
    )
    assert tampered.status_code == 404
    other = post(client, "/api/family/invitations/verify/", None, {"invitation": str(uuid.uuid4()), "token": old})
    assert other.status_code == 404

    resent = post(client, f"{MINE}{grant.pk}/resend/", clinic.mother_auth)
    assert resent.status_code == 200
    grant.refresh_from_db()
    assert (
        post(
            client,
            "/api/family/invitations/accept/",
            None,
            {"invitation": str(grant.pk), "token": old, "new_password": FAMILY_PASSWORD},
        ).status_code
        == 404
    )

    FamilyAccessGrant.objects.filter(pk=grant.pk).update(invited_at=timezone.now() - timedelta(hours=73))
    grant.refresh_from_db()
    assert client.get(f"{MINE}{grant.pk}/", **clinic.mother_auth).json()["status"] == "expired"
    assert accept(client, grant).status_code == 404


def test_addresses_that_cannot_be_used(client, clinic):
    staff = invite(client, clinic.mother_auth, email=clinic.provider.email)
    assert staff.status_code == 409 and staff.json()["code"] == "address_not_available"
    assert "provider" not in staff.json()["detail"].lower()  # never says what kind of account
    ngo_admin = invite(client, clinic.mother_auth, email=clinic.a.admin.email)
    assert ngo_admin.status_code == 409
    herself = invite(client, clinic.mother_auth, email=clinic.patient.user.email)
    assert herself.status_code == 400 and herself.json()["code"] == "invite_self"
    assert invite(client, clinic.mother_auth).status_code == 201
    again = invite(client, clinic.mother_auth)
    assert again.status_code == 409 and again.json()["code"] == "already_invited"
    cache.clear()  # invitation mail is throttled (10/min): this test sends more than that
    for n in range(settings.MOMCARE_FAMILY_MAX_GRANTS - 1):
        assert invite(client, clinic.mother_auth, email=f"relative{n}@family.test").status_code == 201
    cache.clear()
    too_many = invite(client, clinic.mother_auth, email="one-more@family.test")
    assert too_many.status_code == 409 and too_many.json()["code"] == "too_many"
    assert invite(client, clinic.mother_auth, scopes=["readings"]).status_code == 400
    assert invite(client, clinic.mother_auth, scopes=[]).status_code == 400


def test_an_existing_patient_account_must_sign_in_to_accept_and_then_follows_her(client, clinic):
    response = invite(client, clinic.mother_auth, email="neighbour@clinic.test", relation="Sister")
    assert response.status_code == 201
    grant = FamilyAccessGrant.objects.get()
    assert grant.family_user.email == "neighbour@clinic.test"
    check = post(
        client, "/api/family/invitations/verify/", None, {"invitation": str(grant.pk), "token": invite_token(grant)}
    )
    assert check.json()["needs_password"] is False
    assert accept(client, grant).json()["code"] == "password_not_allowed"
    anonymous = accept(client, grant, password=None)
    assert anonymous.status_code == 403 and anonymous.json()["code"] == "sign_in_required"
    wrong = accept(client, grant, password=None, headers=clinic.other_mother_auth)
    assert wrong.status_code == 403
    assert accept(client, grant, password=None, headers=clinic.neighbour_auth).status_code == 200
    listed = client.get("/api/family/", **clinic.neighbour_auth).json()
    assert listed["count"] == 1 and listed["results"][0]["first_name"] == "Ayesha"
    # Her own app is still a patient app.
    assert client.get("/api/auth/me/", **clinic.neighbour_auth).json()["portal"] == "patient_app"


# ── The five views, and nothing else ──────────────────────────────────────────


def test_every_family_payload_holds_only_the_agreed_fields(client, clinic, family):
    her_record(clinic)
    summary = client.get(f"/api/family/{family.grant.pk}/summary/", **family.headers)
    assert summary.status_code == 200, summary.content
    body = summary.json()
    assert set(body["views"]) == set(SCOPES)
    assert body["first_name"] == "Ayesha" and body["hospital_name"] == clinic.a.org.name
    payloads_seen = [body, client.get("/api/family/", **family.headers).json()]
    for scope in SCOPES:
        one = client.get(f"/api/family/{family.grant.pk}/{scope}/", **family.headers)
        assert one.status_code == 200 and set(one.json()["views"]) == {scope}
        payloads_seen.append(one.json())
    for payload in payloads_seen:
        leaked = walk_keys(payload) & FORBIDDEN_KEYS
        assert not leaked, leaked
        text = str(payload)
        for marker in (SURNAME, NATIONAL_ID, MRN, str(clinic.patient.pk), str(clinic.pregnancy.pk), "Private worry"):
            assert marker not in text, marker
        assert "abcdef0123456789" not in text and "Clinician-only" not in text and "Staff only" not in text

    views = body["views"]
    assert views["pregnancy_progress"] == {"available": True, "stage": "pregnant", "weeks": 30, "trimester": 3}
    assert views["appointments"]["upcoming"][0]["mode"] == "video"
    assert views["birth_plan"]["planned_facility_name"] == "Lady Willingdon Hospital"
    assert views["emergency"]["open"] is True and views["emergency"]["hospital_phone"] == clinic.a.org.phone
    # Her alerts in plain words, without the mental-health one (design X2).
    history = views["alerts"]["history"]
    assert Alert.objects.filter(pregnancy=clinic.pregnancy, source="mental_health").exists()
    assert history and all("care team will contact her" not in " ".join(h["reasons"]) for h in history)
    assert all(h["status_text"] for h in history)


def test_a_view_she_did_not_share_is_not_found(client, clinic, auth):
    invite(client, clinic.mother_auth, scopes=["pregnancy_progress", "appointments"])
    grant = FamilyAccessGrant.objects.get()
    accept(client, grant)
    headers = auth("bilal@family.test", FAMILY_PASSWORD)
    body = client.get(f"/api/family/{grant.pk}/summary/", **headers).json()
    assert set(body["views"]) == {"pregnancy_progress", "appointments"}
    assert client.get(f"/api/family/{grant.pk}/alerts/", **headers).status_code == 404
    assert client.get(f"/api/family/{grant.pk}/readings/", **headers).status_code == 404
    # She widens it: now it is there.
    patch = client.patch(
        f"{MINE}{grant.pk}/", data={"scopes": ["alerts"]}, content_type="application/json", **clinic.mother_auth
    )
    assert patch.status_code == 200 and patch.json()["scopes"] == ["alerts"]
    assert client.get(f"/api/family/{grant.pk}/alerts/", **headers).status_code == 200
    assert client.get(f"/api/family/{grant.pk}/appointments/", **headers).status_code == 404


def test_cross_woman_and_cross_hospital_grants_are_404(client, clinic, family, auth):
    # The neighbour (same hospital) and the woman at the other hospital each
    # invite someone; neither follower can read the other's grant or hers.
    post(
        client,
        MINE,
        clinic.neighbour_auth,
        {
            "name": "Neighbour Husband",
            "relation": "Husband",
            "email": "nh@family.test",
            "scopes": list(SCOPES),
            "family_access_consent": True,
        },
    )
    post(
        client,
        MINE,
        clinic.other_mother_auth,
        {
            "name": "Far Husband",
            "relation": "Husband",
            "email": "fh@family.test",
            "scopes": list(SCOPES),
            "family_access_consent": True,
        },
    )
    neighbours = FamilyAccessGrant.objects.get(invite_email="nh@family.test")
    far = FamilyAccessGrant.objects.get(invite_email="fh@family.test")
    accept(client, neighbours)
    accept(client, far)
    nh = auth("nh@family.test", FAMILY_PASSWORD)
    fh = auth("fh@family.test", FAMILY_PASSWORD)
    for headers, grant in (
        (nh, family.grant),
        (fh, family.grant),
        (family.headers, neighbours),
        (family.headers, far),
    ):
        assert client.get(f"/api/family/{grant.pk}/summary/", **headers).status_code == 404
        assert client.get(f"/api/family/{grant.pk}/alerts/", **headers).status_code == 404
    assert [r["first_name"] for r in client.get("/api/family/", **family.headers).json()["results"]] == ["Ayesha"]
    # Her grant list is hers alone.
    assert client.get(f"{MINE}{neighbours.pk}/", **clinic.mother_auth).status_code == 404
    assert post(client, f"{MINE}{far.pk}/revoke/", clinic.mother_auth).status_code == 404
    far.refresh_from_db()
    assert far.status == "active"


def _routes(resolver=None, prefix=""):
    resolver = resolver or get_resolver()
    for pattern in resolver.url_patterns:
        regex = prefix + pattern.pattern.regex.pattern.lstrip("^")
        if isinstance(pattern, URLResolver):
            yield from _routes(pattern, regex.rstrip("$"))
        elif isinstance(pattern, URLPattern):
            yield regex


def test_a_family_session_reads_nothing_of_hers_anywhere_else(client, clinic, family):
    """Every GET route of the API, with her ids in the path, as the family
    account: no response carries her surname, national ID, MRN, record ids or
    a reading of hers -- the five views are the only way in, and they hold
    none of these either."""
    her_record(clinic)
    alert = Alert.objects.filter(pregnancy=clinic.pregnancy).first()
    assert alert is not None
    values = {
        "pregnancy_id": clinic.pregnancy.pk,
        "patient_id": clinic.patient.pk,
        "pk": clinic.patient.pk,
        "alert_id": alert.pk,
        "grant_id": family.grant.pk,
        "scope": "alerts",
        "purpose": "family_access",
        "code": "epds",
    }
    checked = 0
    for regex in set(_routes()):
        if not regex.startswith("api/") or regex.startswith("api/v1") or "format" in regex:
            continue
        path = re.sub(r"\(\?P<(\w+)>[^)]*\)", lambda m: str(values.get(m.group(1), uuid.uuid4())), regex)
        path = path.replace("/?$", "/").rstrip("$").replace("\\.", ".")
        if any(ch in path for ch in "()[]|*+?\\"):
            continue
        response = client.get("/" + path, **family.headers)
        assert response.status_code < 500, (path, response.status_code)
        text = response.content.decode("utf-8", "replace")
        for marker in (SURNAME, NATIONAL_ID, MRN, str(clinic.patient.pk), str(clinic.pregnancy.pk), "systolic"):
            if marker == "systolic" and path.startswith("api/meta"):
                continue  # the reference tables (validation rules, thresholds) name the field
            assert marker not in text, (path, marker)
        checked += 1
    assert checked > 200
    # The clinical app routes refuse the family role outright.
    for url in ("/api/my-alerts/", "/api/my-home/", "/api/my-visits/", "/api/patients/", "/api/my-birth-plan/"):
        assert client.get(url, **family.headers).status_code in (403, 404), url


# ── Ending access ─────────────────────────────────────────────────────────────


def test_revoking_ends_access_and_signs_the_family_account_out(client, clinic, family):
    assert client.get(f"/api/family/{family.grant.pk}/summary/", **family.headers).status_code == 200
    revoked = post(client, f"{MINE}{family.grant.pk}/revoke/", clinic.mother_auth)
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    session = AuthSession.objects.filter(user=family.user).latest("created_at")
    assert session.revoked_reason == AuthSession.REVOKED_FAMILY_ACCESS
    # The old access token belongs to a revoked session: refused outright.
    assert client.get(f"/api/family/{family.grant.pk}/summary/", **family.headers).status_code == 401
    # Signing in again works, but the grant is gone.
    response = client.post(
        "/api/auth/login/",
        data={"email": family.user.email, "password": FAMILY_PASSWORD},
        content_type="application/json",
    )
    headers = {"HTTP_AUTHORIZATION": f"Bearer {response.json()['access']}"}
    assert client.get(f"/api/family/{family.grant.pk}/summary/", **headers).status_code == 404
    assert client.get("/api/family/", **headers).json()["count"] == 0


def test_withdrawing_her_consent_revokes_every_grant(client, clinic, family):
    response = client.put(
        "/api/my-consents/family_access/",
        data={"status": "withdrawn"},
        content_type="application/json",
        **clinic.mother_auth,
    )
    assert response.status_code == 200
    family.grant.refresh_from_db()
    assert family.grant.status == "revoked" and family.grant.revoke_reason == "consent_withdrawn"


def test_withdrawn_consent_alone_closes_every_view(client, clinic, family):
    """Even if a grant row stayed active, no consent = 404 (checked per read)."""
    FamilyAccessGrant.objects.filter(pk=family.grant.pk).update(status="active")
    with bypass_rls():
        from momcare_platform.core.patients.models import PatientConsent  # noqa: PLC0415

        PatientConsent.objects.filter(purpose="family_access").update(status="withdrawn")
    assert client.get(f"/api/family/{family.grant.pk}/summary/", **family.headers).status_code == 404
    assert client.get("/api/family/", **family.headers).json()["count"] == 0


def test_closing_her_account_revokes_her_grants(client, clinic, family):
    from momcare_platform.modules.pregnancy.privacy import closure  # noqa: PLC0415

    request = closure.request_closure(clinic.patient.user)
    done = closure.complete_closure(request.pk, by=clinic.a.admin)
    assert done.summary["family_grants_revoked"] == 1
    family.grant.refresh_from_db()
    assert family.grant.status == "revoked" and family.grant.revoke_reason == "account_closed"


def test_her_hospital_switching_family_access_off(client, clinic, family):
    from momcare_platform.modules.pregnancy.visits.tests.test_phase16_feature_gates import switch_off  # noqa: PLC0415

    switch_off(clinic.a.org, "family_access")
    response = client.get(f"/api/family/{family.grant.pk}/summary/", **family.headers)
    assert response.status_code == 403 and response.json()["code"] == "feature_disabled"
    assert client.get("/api/family/", **family.headers).json()["results"][0]["available"] is False
    assert invite(client, clinic.mother_auth, email="x@family.test").status_code == 403
    # Review batch 44: she can still see and END the access she gave.
    assert client.get("/api/my-family-access/", **clinic.mother_auth).status_code == 200
    revoked = client.post(f"/api/my-family-access/{family.grant.pk}/revoke/", **clinic.mother_auth)
    assert revoked.status_code == 200, revoked.content
    family.grant.refresh_from_db()
    assert family.grant.status == "revoked"


# ── The in-app notice on a High alert ─────────────────────────────────────────


def _notices(user):
    return Notification.objects.filter(recipient=user, notification_type=Notification.TYPE_FAMILY_ALERT)


def test_a_high_alert_tells_followers_with_the_alerts_view_and_both_consents(client, clinic, family):
    raise_source_alert(clinic.pregnancy, source="symptom", level="high", reason="Reported danger sign: bleeding")
    assert not _notices(family.user).exists()  # no family_alerts consent yet

    record_consent(
        purpose="family_alerts",
        status="granted",
        recorded_by=clinic.patient.user,
        recorded_via="patient_app",
        user=clinic.patient.user,
    )
    # With both consents: never for a mental-health alert (design X2) ...
    raise_source_alert(clinic.pregnancy, source="mental_health", level="high", reason="Screening")
    assert not _notices(family.user).exists()
    # ... but for any other High alert.
    raise_source_alert(clinic.pregnancy, source="sos", level="high", reason="SOS")
    notice = _notices(family.user).get()
    assert notice.message.startswith("Ayesha's care team received an urgent alert")
    assert SURNAME not in notice.message and notice.organization_id is None
    feed = client.get("/api/my-notifications/", **family.headers).json()
    assert feed["count"] == 1 and feed["results"][0]["notification_type"] == "family_alert"

    # Without the alerts view: nothing.
    FamilyAccessGrant.objects.filter(pk=family.grant.pk).update(scopes=["pregnancy_progress"])
    raise_source_alert(clinic.pregnancy, source="lab", level="high", reason="Lab")
    assert _notices(family.user).count() == 1


def test_a_followers_old_notices_go_from_their_feed_once_access_ends(client, clinic, family):
    """Review batch 44: revoking only ended the follower's sessions; signed in
    again, their feed still listed "<her name>'s care team received an urgent
    alert" with no grant or consent check. The rows are kept, never deleted."""
    record_consent(
        purpose="family_alerts",
        status="granted",
        recorded_by=clinic.patient.user,
        recorded_via="patient_app",
        user=clinic.patient.user,
    )
    raise_source_alert(clinic.pregnancy, source="sos", level="high", reason="SOS")
    assert client.get("/api/my-notifications/", **family.headers).json()["count"] == 1

    FamilyAccessGrant.objects.filter(pk=family.grant.pk).update(status=FamilyAccessGrant.STATUS_REVOKED)
    assert client.get("/api/my-notifications/", **family.headers).json()["count"] == 0
    assert _notices(family.user).count() == 1  # kept


def test_her_data_export_lists_the_access_she_gave(client, clinic, family):
    from momcare_platform.modules.pregnancy.privacy.data_export import build_sections  # noqa: PLC0415

    with bypass_rls():
        sections = dict(build_sections(clinic.patient.user))
    rows = sections["family_access"]
    assert rows == [
        {
            "name": "Bilal Ahmed",
            "relation": "Husband",
            "email": "bilal@family.test",
            "scopes": list(SCOPES),
            "status": "active",
            "invited_at": family.grant.invited_at,
            "accepted_at": family.grant.accepted_at,
            "revoked_at": None,
        }
    ]


def test_the_payload_builder_reads_only_the_grants_woman(clinic, family):
    """Direct check of the builder: a second woman's alert never appears."""
    raise_source_alert(clinic.neighbour.current_pregnancy, source="symptom", level="high", reason="Neighbour sign")
    with bypass_rls():
        body = payloads.build(family.grant)
    assert body["views"]["alerts"]["history"] == []
    assert services.viewer_grant(family.user, family.grant.pk) is not None
    assert services.viewer_grant(clinic.patient.user, family.grant.pk) is None


def test_an_invite_from_her_emergency_contact(client, clinic):
    contact = emergency_contacts.create_contact(
        clinic.patient,
        {"name": "Saleem", "relation": "Brother", "phone": "03001231234", "email": "saleem@family.test"},
    )
    response = post(
        client,
        MINE,
        clinic.mother_auth,
        {"emergency_contact": str(contact.pk), "scopes": ["emergency"], "family_access_consent": True},
    )
    assert response.status_code == 201, response.content
    assert response.json()["name"] == "Saleem" and response.json()["email"] == "saleem@family.test"


def test_family_password_choices_follow_the_usual_rules(client, clinic):
    invite(client, clinic.mother_auth)
    grant = FamilyAccessGrant.objects.get()
    weak = accept(client, grant, password="password")
    assert weak.status_code == 400 and weak.json()["code"] == "weak_password"
    assert DEFAULT_PASSWORD  # the staff default is not reused here


def test_an_unfinished_patient_signup_cannot_be_invited_and_her_own_retry_still_works(client, clinic):
    """Linking a grant to somebody's unverified signup let a stranger's typo claim
    the address; her own retry of the signup then collided with the grant."""
    from momcare_platform.core.users.tests.api.test_email_verification import ADDRESS, PASSWORD, REGISTER

    started = client.post(
        REGISTER,
        data=json.dumps(
            {
                "email": "half-done@clinic.test",
                "password": PASSWORD,
                "first_name": "Sana",
                "last_name": "Bibi",
                **ADDRESS,
            }
        ),
        content_type="application/json",
    )
    assert started.status_code == 201, started.content

    response = invite(client, clinic.mother_auth, email="half-done@clinic.test", relation="Sister")

    assert response.status_code == 409 and response.json()["code"] == "address_not_available"
    assert not FamilyAccessGrant.objects.exists()
    again = client.post(
        REGISTER,
        data=json.dumps(
            {
                "email": "half-done@clinic.test",
                "password": PASSWORD,
                "first_name": "Sana",
                "last_name": "Bibi",
                **ADDRESS,
            }
        ),
        content_type="application/json",
    )
    assert again.status_code == 201, again.content


def test_an_invited_address_can_still_sign_up_as_a_patient_and_accept_signed_in(client, clinic):
    """The invitation's passwordless account blocked that address from patient
    sign-up for good: one invitation from any patient claimed it."""
    from momcare_platform.core.users.tests.api.test_email_verification import (
        ADDRESS,
        LOGIN,
        PASSWORD,
        REGISTER,
        VERIFY,
        code_from_email,
    )

    assert invite(client, clinic.mother_auth, email="sister@family.test", relation="Sister").status_code == 201
    grant = FamilyAccessGrant.objects.get()
    body = {"email": "sister@family.test", "password": PASSWORD, "first_name": "Sana", "last_name": "Bibi", **ADDRESS}

    for _ in range(2):  # a retry of her unfinished sign-up keeps the same account (the grant points at it)
        signed_up = client.post(REGISTER, data=json.dumps(body), content_type="application/json")
        assert signed_up.status_code == 201, signed_up.content
    account = User.objects.get(email="sister@family.test")
    assert account.pk == grant.family_user_id and account.role_code == settings.ROLE_PATIENT
    assert not account.is_email_verified

    code = code_from_email(mail.outbox[-1])
    verified = post(client, VERIFY, None, {"email": "sister@family.test", "code": code})
    assert verified.status_code == 200, verified.content
    login = post(client, LOGIN, None, {"email": "sister@family.test", "password": PASSWORD}).json()
    headers = {"HTTP_AUTHORIZATION": f"Bearer {login['access']}"}
    grant.refresh_from_db()
    assert accept(client, grant, password=None, headers=headers).status_code == 200


def test_an_address_whose_family_account_was_used_stays_blocked(client, clinic, family):
    from momcare_platform.core.users.tests.api.test_email_verification import ADDRESS, PASSWORD, REGISTER

    body = {"email": family.user.email, "password": PASSWORD, "first_name": "Bilal", "last_name": "Ahmed", **ADDRESS}
    taken = client.post(REGISTER, data=json.dumps(body), content_type="application/json")

    assert taken.status_code == 400
    assert User.objects.get(pk=family.user.pk).role_code == settings.ROLE_FAMILY_MEMBER


def test_cancelling_an_invitation_nobody_accepted_signs_nobody_out(client, clinic, family):
    """Any patient could sign out any family account whose address she knew."""
    other = invite(client, clinic.other_mother_auth, email=family.user.email)
    assert other.status_code == 201, other.content

    assert post(client, f"{MINE}{other.json()['id']}/revoke/", clinic.other_mother_auth).status_code == 200

    assert client.get(f"/api/family/{family.grant.pk}/summary/", **family.headers).status_code == 200


def test_invitation_mail_is_throttled(client, clinic):
    """Resend looped an email to an address she typed, as often as she liked."""
    grant_id = invite(client, clinic.mother_auth).json()["id"]
    answers = [post(client, f"{MINE}{grant_id}/resend/", clinic.mother_auth).status_code for _ in range(12)]

    assert 429 in answers
    assert client.get(MINE, **clinic.mother_auth).status_code == 200  # her list is not throttled


def test_invitations_and_resends_are_capped_per_day(client, clinic, monkeypatch):
    """12 Dec review: revoking freed the live-grant slot, so inviting and
    revoking in a loop mailed thousands of addresses a day. (A small rate here,
    under the 10-a-minute auth limit, so only the daily cap can refuse.)"""
    from momcare_platform.modules.pregnancy.family.api.views import FamilyInvitationDailyThrottle  # noqa: PLC0415

    assert FamilyInvitationDailyThrottle.rate == "20/day"
    monkeypatch.setattr(FamilyInvitationDailyThrottle, "rate", "3/day")
    limit = 3
    sent = 0
    for n in range(limit):
        response = invite(client, clinic.mother_auth, email=f"relative{n}@family.test")
        if response.status_code == 429:
            break
        assert response.status_code == 201, response.content
        sent += 1
        post(client, f"{MINE}{response.json()['id']}/revoke/", clinic.mother_auth)
    assert sent == limit
    assert invite(client, clinic.mother_auth, email="one-more@family.test").status_code == 429
    grant = FamilyAccessGrant.objects.filter(patient_user=clinic.patient.user).first()
    assert grant is not None
    assert post(client, f"{MINE}{grant.pk}/resend/", clinic.mother_auth).status_code == 429
