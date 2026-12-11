"""Platform Admin -- NGO Applications (Phase 10A): every transition, the reason
and document rules, emails per real change, the audit trail, the inbox and
overview, the admin account made on approval, and private document links."""

import pytest
from django.conf import settings
from django.core import mail

from momcare_platform.core.ngo import review
from momcare_platform.core.ngo.models import Ngo, NgoDocument
from momcare_platform.core.ngo.tests.fixtures import application_form
from momcare_platform.core.organization.models import AuditLog
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db

BASE = "/api/platform-admin/ngos/"


@pytest.fixture
def platform(client, auth):
    User.objects.create_user(
        email="platform@momcare.test",
        password="TestPass!2026",
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
    )
    return auth("platform@momcare.test")


@pytest.fixture
def application(client):
    response = client.post("/api/ngo-applications/", data=application_form())
    assert response.status_code == 201, response.content
    mail.outbox.clear()
    return Ngo.objects.get(pk=response.json()["id"])


def act(client, platform, ngo, action, note=""):
    return client.post(f"{BASE}{ngo.pk}/{action}/", data={"note": note}, content_type="application/json", **platform)


def verify_required(client, platform, ngo):
    for doc in ngo.documents.filter(doc_type__in=NgoDocument.REQUIRED_TYPES):
        response = client.post(f"{BASE}{ngo.pk}/documents/{doc.pk}/verify/", **platform)
        assert response.status_code == 200, response.content


def set_status(ngo, status):
    Ngo.objects.filter(pk=ngo.pk).update(status=status)
    ngo.refresh_from_db()


ALL = ("start-review", "approve", "reject", "suspend", "reactivate")
ALLOWED = {
    "pending": {"start-review": "under_review"},
    "under_review": {"approve": "verified", "reject": "rejected"},
    "verified": {"suspend": "suspended"},
    "suspended": {"reactivate": "verified"},
    "rejected": {},
}


@pytest.mark.parametrize("start", list(ALLOWED))
@pytest.mark.parametrize("action", ALL)
def test_every_transition_follows_the_table(client, platform, application, start, action):
    set_status(application, start)
    if action == "approve":
        verify_status = NgoDocument.STATUS_VERIFIED
        application.documents.update(status=verify_status)
    response = act(client, platform, application, action, note="Checked by phone with the registrar.")
    expected = ALLOWED[start].get(action)
    application.refresh_from_db()
    if expected is None:
        assert response.status_code == 400, response.content
        assert response.json()["code"] == "invalid_transition"
        assert application.status == start
    else:
        assert response.status_code == 200, response.content
        assert application.status == expected
        assert response.json()["status"] == expected


@pytest.mark.parametrize(("start", "action"), [("under_review", "reject"), ("verified", "suspend")])
def test_reject_and_suspend_need_a_reason(client, platform, application, start, action):
    set_status(application, start)
    response = act(client, platform, application, action, note="   ")
    assert response.status_code == 400
    assert response.json()["code"] == "reason_required"


def test_approval_needs_both_required_documents_verified(client, platform, application):
    assert act(client, platform, application, "start-review").status_code == 200
    response = act(client, platform, application, "approve")
    assert response.status_code == 400
    assert response.json()["code"] == "documents_not_verified"
    cert = application.documents.get(doc_type="registration_certificate")
    client.post(f"{BASE}{application.pk}/documents/{cert.pk}/verify/", **platform)
    assert act(client, platform, application, "approve").json()["code"] == "documents_not_verified"


def test_documents_are_checked_only_under_review_and_a_rejection_needs_a_reason(client, platform, application):
    doc = application.documents.first()
    response = client.post(f"{BASE}{application.pk}/documents/{doc.pk}/verify/", **platform)
    assert response.status_code == 400
    assert response.json()["code"] == "review_not_started"
    act(client, platform, application, "start-review")
    url = f"{BASE}{application.pk}/documents/{doc.pk}/reject/"
    assert client.post(url, data={"reason": " "}, content_type="application/json", **platform).status_code == 400
    response = client.post(
        url, data={"reason": "The stamp is unreadable."}, content_type="application/json", **platform
    )
    assert response.status_code == 200
    assert response.json()["document"]["status"] == "rejected"
    assert response.json()["document"]["rejection_reason"] == "The stamp is unreadable."
    # A re-check can verify it after all, and the reason goes.
    response = client.post(f"{BASE}{application.pk}/documents/{doc.pk}/verify/", **platform)
    assert response.json()["document"]["status"] == "verified"
    assert response.json()["document"]["rejection_reason"] == ""


def test_full_lifecycle_creates_the_admin_and_sends_one_email_per_change(client, platform, application, auth):
    assert act(client, platform, application, "start-review").status_code == 200
    verify_required(client, platform, application)
    response = act(client, platform, application, "approve")
    assert response.status_code == 200
    body = response.json()
    assert body["badge"] == "Verified by MomCare"
    assert body["status_label"] == "Verified by MomCare"
    admin = User.objects.get(email="zara@roshni.test")
    assert admin.role.code == settings.ROLE_NGO_ADMIN
    assert admin.ngo_id == application.pk and admin.organization_id is None
    assert admin.requires_password_reset and not admin.has_usable_password()
    assert str(admin.timezone) == "Asia/Karachi"  # the NGO's country, not UTC
    assert act(client, platform, application, "suspend", "Complaints under investigation.").status_code == 200
    assert act(client, platform, application, "reactivate").status_code == 200
    subjects = [m.subject for m in mail.outbox]
    assert len(subjects) == 4
    assert "review" in subjects[0]
    assert "Verified by MomCare" in subjects[1]
    # The invitation is a one-time link on the NGO portal's page, never a password.
    assert "/reset-password/ngo/" in mail.outbox[1].body
    assert "Government" not in mail.outbox[1].body.replace("not a government verification", "")
    assert "suspended" in subjects[2] and "Complaints under investigation." in mail.outbox[2].body
    assert "restored" in subjects[3]
    actions = list(
        PlatformAuditLog.objects.filter(target_type="ngo", target_id=str(application.pk))
        .order_by("created_at")
        .values_list("action", flat=True)
    )
    assert actions == [
        "ngo.start_review",
        "ngo.document_verify",
        "ngo.document_verify",
        "ngo.approve",
        "ngo.suspend",
        "ngo.reactivate",
    ]


def test_a_refused_decision_sends_nothing_and_records_nothing(client, platform, application):
    act(client, platform, application, "approve")
    assert mail.outbox == []
    assert not PlatformAuditLog.objects.filter(target_id=str(application.pk)).exists()


def test_approval_refused_when_the_admin_email_is_taken(client, platform, application, make_hospital):
    act(client, platform, application, "start-review")
    verify_required(client, platform, application)
    User.objects.create_user(email="zara@roshni.test", password="x")
    response = act(client, platform, application, "approve")
    assert response.status_code == 409
    assert response.json()["code"] == "admin_email_taken"
    application.refresh_from_db()
    assert application.status == Ngo.STATUS_UNDER_REVIEW


def test_request_more_information(client, platform, application):
    url = f"{BASE}{application.pk}/request-info/"
    assert client.post(url, data={"message": " "}, content_type="application/json", **platform).status_code == 400
    response = client.post(
        url, data={"message": "Please send the renewal certificate."}, content_type="application/json", **platform
    )
    assert response.status_code == 201
    assert response.json()["application"]["info_requests"][0]["message"] == "Please send the renewal certificate."
    assert "renewal certificate" in mail.outbox[-1].body
    set_status(application, Ngo.STATUS_VERIFIED)
    response = client.post(url, data={"message": "More?"}, content_type="application/json", **platform)
    assert response.status_code == 400


def test_document_file_link_is_signed_and_audited(client, platform, application):
    doc = application.documents.first()
    response = client.get(f"{BASE}{application.pk}/documents/{doc.pk}/file-link/", **platform)
    assert response.status_code == 200
    link = response.json()["link"]
    assert link["expires_in"] == settings.MOMCARE_MEDIA_LINK_MAX_AGE
    assert AuditLog.objects.filter(resource="media-asset", resource_id=str(doc.asset_id)).exists()
    download = client.get(link["url"].replace("http://testserver", ""))
    assert download.status_code == 200
    # Without the signature the file is not served.
    path = link["url"].split("?")[0].replace("http://testserver", "")
    assert client.get(path).status_code == 401


def test_detail_has_the_contract_shape(client, platform, application):
    body = client.get(f"{BASE}{application.pk}/", **platform).json()
    assert body["status"] == "pending" and body["group"] == "pending"
    assert body["organization"]["name"] == "Roshni Health Trust"
    assert body["organization"]["province"] == "Punjab"
    assert body["legal"]["registration_number"] == "RS-2015-778"
    assert body["representative"]["national_id"] == "35202-1234567-1"
    assert {d["type"] for d in body["documents"]} == {"registration_certificate", "authorization_letter"}
    assert body["available_actions"] == ["start_review"]
    assert body["unverified_required_documents"] == ["registration_certificate", "authorization_letter"]
    assert body["service_areas"][0]["admin1_name"] == "Punjab"


def test_list_search_and_status_filter(client, platform, application):
    rows = client.get(f"{BASE}?status=pending,under_review&search=roshni", **platform).json()["results"]
    assert [r["id"] for r in rows] == [str(application.pk)]
    assert client.get(f"{BASE}?status=verified", **platform).json()["count"] == 0


def test_applications_inbox_and_overview_include_ngos(client, platform, application, make_hospital):
    make_hospital("Inbox Hospital", status="pending")
    rows = client.get("/api/platform-admin/applications/", **platform).json()["results"]
    kinds = {r["type"] for r in rows}
    assert kinds == {"hospital", "ngo"}
    ngo_row = next(r for r in rows if r["type"] == "ngo")
    assert ngo_row["key"] == f"ngo:{application.pk}"
    assert ngo_row["group"] == "pending" and ngo_row["identifier"] == "RS-2015-778"
    only_ngos = client.get("/api/platform-admin/applications/?type=ngo&group=pending", **platform).json()
    assert only_ngos["count"] == 1
    overview = client.get("/api/platform-admin/overview/", **platform).json()
    assert overview["ngos"]["pending"] == 1 and overview["ngos"]["total"] == 1
    assert overview["pending_ngo_applications"] == 1
    assert any(r["type"] == "ngo" for r in overview["recent_applications"])
    activity = client.get("/api/platform-admin/activity/?target_type=ngo", **platform)
    assert activity.status_code == 200


@pytest.mark.parametrize("role", ["hospital_admin", "ngo_admin"])
def test_other_roles_cannot_review(client, auth, application, make_hospital, role):
    from momcare_platform.core.ngo.tests.fixtures import make_ngo

    if role == "hospital_admin":
        headers = auth(make_hospital("Curious Hospital").admin.email)
    else:
        made = make_ngo("Curious NGO")
        headers = auth(made.admin.email, made.password)
    assert client.get(BASE, **headers).status_code == 403
    assert act(client, headers, application, "start-review").status_code == 403
    assert client.post("/api/platform-admin/applications/", **headers).status_code == 403


def test_anonymous_gets_401(client, application):
    assert client.get(BASE).status_code == 401


def test_rules_table_matches_the_frontend():
    assert review.TRANSITIONS == {
        "pending": {"start_review": "under_review"},
        "under_review": {"approve": "verified", "reject": "rejected"},
        "verified": {"suspend": "suspended"},
        "suspended": {"reactivate": "verified"},
        "rejected": {},
    }
