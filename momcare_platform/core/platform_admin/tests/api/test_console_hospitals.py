"""Phase 9: hospital review from the platform console.

The transition and reason rules come from the frontend's
``platformAdminRepository.ts``; every allowed and every refused move is
checked here, with exactly one email per genuine change.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.core import mail
from django.db import IntegrityError, InternalError, ProgrammingError, transaction

from momcare_platform.core.organization.admin import OrganizationAdminForm
from momcare_platform.core.organization.models import Organization, OrganizationDecision
from momcare_platform.core.organization.review import TRANSITIONS
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.platform_admin.tests.conftest import CONSOLE, post

pytestmark = pytest.mark.django_db

ALL_ACTIONS = ("approve", "reject", "suspend", "reactivate")
STATUSES = ("pending", "approved", "rejected", "suspended")
ALLOWED = [(status, action, target) for status, moves in TRANSITIONS.items() for action, target in moves.items()]
REFUSED = [(status, action) for status in STATUSES for action in ALL_ACTIONS if action not in TRANSITIONS[status]]
SUBJECT_WORDS = {
    "approve": "has been approved",
    "reject": "was not approved",
    "suspend": "has been suspended",
    "reactivate": "has been restored",
}


def decide(client, root, org, action, note=""):
    return post(client, f"{CONSOLE}/hospitals/{org.pk}/{action}/", root, {"note": note})


# ── The transition table ────────────────────────────────────────────────────


def test_the_rules_match_the_frontend_table():
    """platformAdminRepository.ts HOSPITAL_TRANSITIONS, verbatim."""
    assert TRANSITIONS == {
        "pending": {"approve": "approved", "reject": "rejected"},
        "approved": {"suspend": "suspended"},
        "suspended": {"reactivate": "approved"},
        "rejected": {},
    }


@pytest.mark.parametrize(("start", "action", "target"), ALLOWED)
def test_every_allowed_transition(client, root, make_hospital, start, action, target):
    hospital = make_hospital(f"Allowed {start} {action}", status=start)
    mail.outbox.clear()

    response = decide(client, root, hospital.org, action, note="Checked the register and phoned the hospital.")

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == target
    assert body["decision"]["from_status"] == start
    assert body["decision"]["to_status"] == target
    assert body["decision"]["action"] == action
    assert body["decision"]["decided_by_email"] == "root@momcare.test"
    assert body["review"]["reviewed_by"]["email"] == "root@momcare.test"
    assert body["review"]["reviewed_at"]
    assert body["email_sent"] is True
    hospital.org.refresh_from_db()
    assert hospital.org.status == target
    # Exactly one email, to the owner, of the right kind.
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [hospital.admin.email]
    assert SUBJECT_WORDS[action] in mail.outbox[0].subject
    assert OrganizationDecision.objects.filter(organization=hospital.org).count() == 1
    assert PlatformAuditLog.objects.filter(action=f"hospital.{action}", target_id=str(hospital.org.pk)).count() == 1


@pytest.mark.parametrize(("start", "action"), REFUSED)
def test_every_other_transition_is_refused(client, root, make_hospital, start, action):
    hospital = make_hospital(f"Refused {start} {action}", status=start)
    mail.outbox.clear()

    response = decide(client, root, hospital.org, action, note="A reason, so only the transition is wrong.")

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_transition"
    hospital.org.refresh_from_db()
    assert hospital.org.status == start
    assert mail.outbox == []
    assert not OrganizationDecision.objects.filter(organization=hospital.org).exists()
    assert not PlatformAuditLog.objects.filter(target_id=str(hospital.org.pk)).exists()


def test_a_rejected_hospital_is_final(client, root, make_hospital):
    """The frontend's decision D5: a rejected applicant re-applies."""
    hospital = make_hospital("Rejected Final", status="pending")
    assert decide(client, root, hospital.org, "reject", note="Licence not on the register.").status_code == 200

    for action in ALL_ACTIONS:
        assert decide(client, root, hospital.org, action, note="Second look").status_code == 400


@pytest.mark.parametrize(("start", "action"), [("pending", "reject"), ("approved", "suspend")])
@pytest.mark.parametrize("note", ["", "   ", "\n\t"])
def test_reject_and_suspend_need_a_reason(client, root, make_hospital, start, action, note):
    hospital = make_hospital(f"No reason {start} {action} {len(note)}", status=start)
    mail.outbox.clear()

    response = decide(client, root, hospital.org, action, note=note)

    assert response.status_code == 400
    assert response.json()["code"] == "reason_required"
    hospital.org.refresh_from_db()
    assert hospital.org.status == start
    assert mail.outbox == []
    assert not OrganizationDecision.objects.filter(organization=hospital.org).exists()


@pytest.mark.parametrize(("start", "action"), [("pending", "approve"), ("suspended", "reactivate")])
def test_approve_and_reactivate_need_no_reason(client, root, make_hospital, start, action):
    hospital = make_hospital(f"Reasonless {action}", status=start)
    assert decide(client, root, hospital.org, action).status_code == 200


def test_a_note_that_is_too_long_is_refused(client, root, make_hospital):
    hospital = make_hospital("Long Note", status="pending")
    response = decide(client, root, hospital.org, "reject", note="x" * 2001)
    assert response.status_code == 400


# ── Side effects ────────────────────────────────────────────────────────────


def test_approval_creates_the_default_location_and_lets_the_owner_sign_in(client, root, make_hospital):
    hospital = make_hospital("Approve Then Login", status="pending")
    login = {"email": hospital.admin.email, "password": hospital.password}
    assert client.post("/api/auth/login/", data=login, content_type="application/json").status_code == 403

    assert decide(client, root, hospital.org, "approve").status_code == 200

    assert hospital.org.locations.filter(is_active=True).count() == 1
    assert client.post("/api/auth/login/", data=login, content_type="application/json").status_code == 200


def test_suspension_locks_the_hospital_out_at_once(client, root, two_hospitals, auth):
    """Phase 1's per-request status check: the very next call with a token
    issued before the suspension is refused, and so is a new sign-in."""
    staff_headers = auth(two_hospitals.provider.email)
    assert client.get("/api/organization/me/", **staff_headers).status_code == 200

    assert decide(client, root, two_hospitals.live.org, "suspend", note="Licence expired.").status_code == 200

    response = client.get("/api/organization/me/", **staff_headers)
    assert response.status_code == 401
    assert response.json()["code"] == "organization_access_denied"
    login = client.post(
        "/api/auth/login/",
        data={"email": two_hospitals.provider.email, "password": "TestPass!2026"},
        content_type="application/json",
    )
    assert login.status_code == 403
    assert login.json()["org_status"] == "suspended"


def test_reactivation_restores_access(client, root, two_hospitals, auth):
    decide(client, root, two_hospitals.live.org, "suspend", note="Licence expired.")
    decide(client, root, two_hospitals.live.org, "reactivate", note="Renewed licence seen.")
    assert client.get("/api/organization/me/", **auth(two_hospitals.provider.email)).status_code == 200


def test_history_keeps_every_decision_and_the_note_is_never_stale(client, root, make_hospital):
    hospital = make_hospital("History", status="pending")
    decide(client, root, hospital.org, "approve", note="Register checked.")
    decide(client, root, hospital.org, "suspend", note="Complaint under review.")
    response = decide(client, root, hospital.org, "reactivate")

    body = response.json()
    # The reactivation had no note: the suspension's reason must not look like its reason.
    assert body["review"]["review_note"] == ""
    assert [d["action"] for d in body["decisions"]] == ["reactivate", "suspend", "approve"]
    assert [d["note"] for d in body["decisions"]] == ["", "Complaint under review.", "Register checked."]
    assert body["available_actions"] == ["suspend"]


def test_one_email_per_change_across_a_whole_lifecycle(client, root, make_hospital):
    hospital = make_hospital("Lifecycle Mail", status="pending")
    mail.outbox.clear()
    decide(client, root, hospital.org, "approve")
    decide(client, root, hospital.org, "approve")  # refused: no second email
    decide(client, root, hospital.org, "suspend", note="Unpaid regulator fee.")
    decide(client, root, hospital.org, "suspend", note="Again")  # refused
    decide(client, root, hospital.org, "reactivate")

    subjects = [m.subject for m in mail.outbox]
    assert len(subjects) == 3
    assert "approved" in subjects[0]
    assert "suspended" in subjects[1]
    assert "Unpaid regulator fee." in mail.outbox[1].body
    assert "restored" in subjects[2]


def test_the_rejection_email_carries_the_reason(client, root, make_hospital):
    hospital = make_hospital("Reason Mail", status="pending")
    mail.outbox.clear()
    decide(client, root, hospital.org, "reject", note="Licence number not found on the register.")
    assert "Licence number not found on the register." in mail.outbox[0].body


# ── Append-only, at the database ────────────────────────────────────────────


def test_decision_history_cannot_be_rewritten(client, root, make_hospital):
    hospital = make_hospital("Immutable", status="pending")
    decide(client, root, hospital.org, "approve", note="ok")
    decision = OrganizationDecision.objects.get(organization=hospital.org)

    with pytest.raises(RuntimeError):
        decision.save()
    with pytest.raises(RuntimeError):
        decision.delete()
    for attempt in (
        lambda: OrganizationDecision.objects.filter(pk=decision.pk).update(note="rewritten"),
        lambda: OrganizationDecision.objects.filter(pk=decision.pk).delete(),
        lambda: PlatformAuditLog.objects.filter(target_id=str(hospital.org.pk)).update(note="rewritten"),
        lambda: PlatformAuditLog.objects.filter(target_id=str(hospital.org.pk))._raw_delete("default"),
    ):
        with pytest.raises((InternalError, ProgrammingError, IntegrityError)), transaction.atomic():
            attempt()
    decision.refresh_from_db()
    assert decision.note == "ok"


# ── Django admin goes through the same rules ────────────────────────────────


def _admin_form(org, **changes):
    # A fresh copy each time: a bound form writes its values into its instance.
    org = Organization.objects.get(pk=org.pk)
    data = {
        field.name: getattr(org, field.attname)
        for field in Organization._meta.concrete_fields
        if field.editable and field.name != "id"
    }
    data["timezone"] = str(org.timezone)
    data.update(changes)
    return OrganizationAdminForm(data=data, instance=org)


def test_admin_form_refuses_a_transition_the_rules_do_not_allow(make_hospital):
    hospital = make_hospital("Admin Rejected", status="rejected")
    form = _admin_form(hospital.org, status="approved", review_note="Changed my mind")
    assert not form.is_valid()
    assert "status" in form.errors


def test_admin_form_requires_a_new_reason_to_suspend(make_hospital):
    hospital = make_hospital("Admin Suspend")
    form = _admin_form(hospital.org, status="suspended", review_note="")
    assert not form.is_valid()
    assert "review_note" in form.errors

    form = _admin_form(hospital.org, status="suspended", review_note="Regulator notice received.")
    assert form.is_valid(), form.errors
    assert form.decision_action == "suspend"


def test_admin_bulk_approve_uses_the_service(client, make_hospital, platform_admin):
    from django.contrib.admin.sites import site  # noqa: PLC0415
    from django.contrib.messages.storage.fallback import FallbackStorage  # noqa: PLC0415
    from django.test import RequestFactory  # noqa: PLC0415

    hospital = make_hospital("Admin Bulk", status="pending")
    rejected = make_hospital("Admin Bulk Rejected", status="rejected")
    request: Any = RequestFactory().post("/admin/")
    request.user = platform_admin
    request.session = {}
    request._messages = FallbackStorage(request)
    model_admin: Any = site._registry[Organization]

    model_admin.approve_hospitals(request, Organization.objects.filter(pk__in=[hospital.org.pk, rejected.org.pk]))

    hospital.org.refresh_from_db()
    rejected.org.refresh_from_db()
    assert hospital.org.status == "approved"
    assert rejected.org.status == "rejected"  # refused by the rules, not forced
    assert PlatformAuditLog.objects.filter(action="hospital.approve", target_id=str(hospital.org.pk)).exists()


# ── List, detail, filters ───────────────────────────────────────────────────


def test_list_filters_searches_orders_and_pages(client, root, make_hospital):
    a = make_hospital("Alpha Care", status="pending")
    make_hospital("Beta Care", status="approved")
    make_hospital("Gamma Care", status="rejected")
    Organization.objects.filter(pk=a.org.pk).update(license_number="PMDC-7781")

    body = client.get(f"{CONSOLE}/hospitals/?status=pending", **root).json()
    assert {row["name"] for row in body["results"]} == {"Alpha Care"}
    assert set(body) >= {"count", "page", "page_size", "total_pages", "next", "previous", "results"}

    body = client.get(f"{CONSOLE}/hospitals/?search=7781", **root).json()
    assert [row["name"] for row in body["results"]] == ["Alpha Care"]

    body = client.get(f"{CONSOLE}/hospitals/?ordering=name", **root).json()
    assert [row["name"] for row in body["results"]] == ["Alpha Care", "Beta Care", "Gamma Care"]

    body = client.get(f"{CONSOLE}/hospitals/?status=pending,rejected&ordering=-name", **root).json()
    assert [row["name"] for row in body["results"]] == ["Gamma Care", "Alpha Care"]

    body = client.get(f"{CONSOLE}/hospitals/?page_size=1", **root).json()
    assert body["count"] == 3
    assert body["total_pages"] == 3


def test_detail_has_what_the_reviewer_checks(client, root, two_hospitals):
    org = two_hospitals.live.org
    body = client.get(f"{CONSOLE}/hospitals/{org.pk}/", **root).json()
    assert body["owner"]["email"] == two_hospitals.live.admin.email
    assert body["contact"] == {"email": org.email, "phone": org.phone}
    assert body["address"]["city"] == "Islamabad"
    assert body["counts"]["staff"] == 3
    assert body["license"]["uploaded"] is False
    assert body["available_actions"] == ["suspend"]
    assert body["reason_required_actions"] == ["reject", "suspend"]


def test_unknown_hospital_is_404(client, root):
    response = client.get(f"{CONSOLE}/hospitals/00000000-0000-0000-0000-000000000000/", **root)
    assert response.status_code == 404
    response = post(client, f"{CONSOLE}/hospitals/00000000-0000-0000-0000-000000000000/approve/", root)
    assert response.status_code == 404


def test_applications_inbox_rows(client, root, two_hospitals):
    body = client.get(f"{CONSOLE}/applications/?group=pending", **root).json()
    assert [row["name"] for row in body["results"]] == ["Pending Maternity"]
    row = body["results"][0]
    assert row["type"] == "hospital"
    assert row["key"] == f"hospital:{two_hospitals.pending.org.pk}"
    assert client.get(f"{CONSOLE}/applications/?type=ngo", **root).json()["count"] == 0
