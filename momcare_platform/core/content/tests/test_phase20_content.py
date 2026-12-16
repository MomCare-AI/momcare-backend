"""Phase 20 (design A4/X10): the content override layer with approval -- the
console workflow, the email templates, consent texts, crisis helplines, and
the safety rules (required placeholders, locked emails, immutable versions, a
broken override falling back to the code default)."""

from __future__ import annotations

import logging

import pytest
from django.conf import settings
from django.core import mail
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.common import email_templates
from momcare_platform.core.common.mail import send_staff_invitation
from momcare_platform.core.content.models import ContentVersion
from momcare_platform.core.content.tests.conftest import CONSOLE
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db

INVITE_BODY = "Hi {first_name}, {hospital_name} invited you. Set your password: {link}\n\n— MomCare"


def post(client, path, headers, body=None):
    return client.post(path, data=body or {}, content_type="application/json", **headers)


def versions_url(kind, key):
    return f"{CONSOLE}/{kind}/{key}/versions/"


def step(client, headers, kind, key, version_id, name, body=None):
    return post(client, f"{versions_url(kind, key)}{version_id}/{name}/", headers, body)


def publish_new(client, headers, kind, key, payload, note="test"):
    created = post(client, versions_url(kind, key), headers, {"payload": payload, "note": note})
    assert created.status_code == 201, created.content
    version_id = created.json()["id"]
    for name in ("submit", "approve", "publish"):
        response = step(client, headers, kind, key, version_id, name)
        assert response.status_code == 200, (name, response.content)
    return version_id


@pytest.fixture
def invitee(make_hospital):
    hospital = make_hospital("Content Maternity")
    user = User.objects.create_user(
        email="nurse@contentmaternity.test",
        password=None,
        first_name="Nadia",
        last_name="Shah",
        role=Role.objects.get(code=settings.ROLE_NURSE),
        organization=hospital.org,
    )
    mail.outbox.clear()
    return user, hospital.org


def invite(invitee_pair):
    user, org = invitee_pair
    send_staff_invitation(user, "https://portal.example.test/set/abc", org)
    return mail.outbox[-1]


# ── Who may use the console ──────────────────────────────────────────────────


def test_the_console_is_for_platform_admins_only(client, root, make_hospital, auth):
    hospital = make_hospital("Not Platform")
    hospital_admin = auth(hospital.admin.email)
    assert client.get(f"{CONSOLE}/").status_code == 401
    assert client.get(f"{CONSOLE}/", **hospital_admin).status_code == 403
    assert post(client, versions_url("tip", "a-new-tip"), hospital_admin, {"payload": {}}).status_code == 403
    assert client.get(f"{CONSOLE}/", **root).status_code == 200


def test_the_kinds_and_their_keys(client, root):
    body = client.get(f"{CONSOLE}/", **root).json()
    assert {row["type"] for row in body["results"]} == {
        "tip",
        "weekly_content",
        "consent_text",
        "email_template",
        "danger_sign_text",
        "crisis_helpline",
    }
    keys = {row["key"]: row for row in client.get(f"{CONSOLE}/?type=email_template", **root).json()["results"]}
    assert keys["staff_invitation"]["has_default"] is True and keys["staff_invitation"]["required_placeholders"] == [
        "link"
    ]
    assert keys["alert_staff"]["locked"] is True and keys["alert_family"]["locked"] is True
    assert client.get(f"{CONSOLE}/?type=nonsense", **root).status_code == 404


# ── Email wording: the whole workflow, and the rollback ─────────────────────


def test_an_email_wording_is_approved_published_retired_and_republished(client, root, invitee):
    created = post(
        client, versions_url("email_template", "staff_invitation"), root, {"payload": {"body": INVITE_BODY}}
    )
    assert created.status_code == 201, created.content
    version = created.json()
    assert version["status"] == "draft" and version["number"] == 1
    # Fields left out are copied from what is served now (the code default).
    assert version["payload"]["subject"] == email_templates.TEMPLATES["staff_invitation"].subject
    # A draft changes nothing yet.
    assert "To finish setting it up" in invite(invitee).body

    for name in ("submit", "approve", "publish"):
        assert step(client, root, "email_template", "staff_invitation", version["id"], name).status_code == 200
    email = invite(invitee)
    assert email.body.startswith("Hi Nadia, Content Maternity invited you. Set your password: https://")

    retired = step(client, root, "email_template", "staff_invitation", version["id"], "retire")
    assert retired.json()["status"] == "retired"
    assert "To finish setting it up" in invite(invitee).body  # back to the code default

    again = step(client, root, "email_template", "staff_invitation", version["id"], "publish")
    assert again.status_code == 200 and again.json()["status"] == "published"
    assert invite(invitee).body.startswith("Hi Nadia")

    actions = list(
        PlatformAuditLog.objects.filter(target_type="content", target_id=version["id"]).values_list(
            "action", flat=True
        )
    )
    assert sorted(actions) == sorted(
        ["content.create", "content.submit", "content.approve", "content.publish", "content.retire", "content.publish"]
    )


def test_publishing_a_new_version_retires_the_previous_one(client, root, invitee):
    first = publish_new(client, root, "email_template", "staff_invitation", {"body": INVITE_BODY})
    second = publish_new(client, root, "email_template", "staff_invitation", {"body": "Welcome {first_name}: {link}"})
    assert ContentVersion.objects.get(pk=first).status == "retired"
    assert ContentVersion.objects.get(pk=second).status == "published"
    assert invite(invitee).body.startswith("Welcome Nadia: https://")


@pytest.mark.parametrize(
    ("payload", "field", "fragment"),
    [
        ({"body": "Hello {first_name}, welcome."}, "body", "{link}"),  # the required link removed
        ({"body": "Your password is {password}: {link}"}, "body", "Unknown placeholder"),
        ({"body": "Hello {user.password} {link}"}, "body", "Curly braces"),
        ({"body": "Hello {first_name {link}"}, "body", "Curly braces"),
        ({"subject": "Two\nlines", "body": INVITE_BODY}, "subject", "single line"),
        ({"subject": "", "body": INVITE_BODY}, "subject", "required"),
        ({"colour": "red"}, "colour", "Unknown field"),
    ],
)
def test_a_template_that_cannot_be_used_is_refused_at_save(client, root, payload, field, fragment):
    response = post(client, versions_url("email_template", "staff_invitation"), root, {"payload": payload})
    assert response.status_code == 400, response.content
    assert fragment in " ".join(response.json()[field])
    assert not ContentVersion.objects.exists()


def test_a_template_without_its_required_placeholder_cannot_be_published(client, root, root_user):
    # Even if one reached "approved" by another path, publication checks again.
    forced = ContentVersion.objects.create(
        kind="email_template",
        key="staff_invitation",
        number=1,
        payload={"subject": "Join us", "body": "Hello {first_name}."},
        status="approved",
        created_by=root_user,
        approved_by=root_user,
    )
    response = step(client, root, "email_template", "staff_invitation", forced.pk, "publish")
    assert response.status_code == 400 and "{link}" in " ".join(response.json()["body"])
    forced.refresh_from_db()
    assert forced.status == "approved"


class _Captured:
    """Records from one module's logger, whatever the suite's logging setup:
    another test re-applies LOGGING (``disable_existing_loggers``), which
    disables loggers made before it and stops what caplog would see."""

    def __init__(self, name: str):
        self.logger = logging.getLogger(name)
        self.records: list[logging.LogRecord] = []

    def __enter__(self):
        self.handler = logging.Handler(logging.DEBUG)
        self.handler.emit = self.records.append  # type: ignore[method-assign,assignment]
        self.state = (self.logger.disabled, self.logger.level)
        self.logger.disabled = False
        self.logger.setLevel(logging.DEBUG)
        self.logger.addHandler(self.handler)
        return self

    def __exit__(self, *exc):
        self.logger.removeHandler(self.handler)
        self.logger.disabled, level = self.state
        self.logger.setLevel(level)

    def text(self) -> str:
        return " ".join(record.getMessage() for record in self.records)


def test_a_broken_published_override_falls_back_to_the_code_default(invitee, root_user):
    # Written straight to the database (a hand edit, or a code change that
    # made it stale): the API would never have accepted it.
    broken = ContentVersion.objects.create(
        kind="email_template",
        key="staff_invitation",
        number=1,
        payload={"subject": "Hello {first_name}", "body": "Hello {first_name}, your secret is {unknown}"},
        status="published",
        created_by=root_user,
    )
    with _Captured("momcare_platform.core.common.email_templates") as captured:
        email = invite(invitee)
    assert "To finish setting it up" in email.body and "your secret" not in email.body
    assert email.subject == "Activate your MomCare account for Content Maternity"
    logged = captured.text()
    assert str(broken.pk) in logged and "your secret" not in logged and "Nadia" not in logged


def test_alert_family_and_ops_emails_cannot_be_overridden(client, root):
    for key in email_templates.LOCKED_EMAIL_KEYS:
        response = post(client, versions_url("email_template", key), root, {"payload": {"body": "x"}})
        assert response.status_code == 400 and response.json()["code"] == "locked", key
        assert client.get(f"{CONSOLE}/email_template/{key}/", **root).status_code == 404
    # Nothing an alert sends is a template at all.
    assert not any(k.startswith(("alert", "family", "ops")) for k in email_templates.TEMPLATES)
    unknown = post(client, versions_url("email_template", "made_up"), root, {"payload": {"body": "x"}})
    assert unknown.json()["code"] == "unknown_key"


def test_the_preview_renders_the_sample_context(client, root):
    created = post(
        client, versions_url("email_template", "staff_invitation"), root, {"payload": {"body": INVITE_BODY}}
    ).json()
    preview = step(client, root, "email_template", "staff_invitation", created["id"], "preview")
    assert preview.status_code == 200
    rendered = preview.json()["rendered"]
    assert rendered["body"].startswith("Hi Amina, City Maternity Hospital invited you.")
    assert rendered["required_placeholders"] == ["link"]
    assert ContentVersion.objects.get(pk=created["id"]).status == "draft"  # changed nothing


# ── The workflow's order, and what can never change ─────────────────────────


def test_the_workflow_order_is_enforced(client, root):
    created = post(
        client, versions_url("email_template", "password_reset"), root, {"payload": {"subject": "Reset it"}}
    ).json()
    vid = created["id"]
    assert step(client, root, "email_template", "password_reset", vid, "approve").json()["code"] == "not_submitted"
    assert step(client, root, "email_template", "password_reset", vid, "publish").json()["code"] == "not_approved"
    assert step(client, root, "email_template", "password_reset", vid, "retire").json()["code"] == "not_published"
    edited = client.patch(
        f"{versions_url('email_template', 'password_reset')}{vid}/",
        data={"payload": {"subject": "Reset your password"}, "note": "clearer"},
        content_type="application/json",
        **root,
    )
    assert edited.status_code == 200 and edited.json()["payload"]["subject"] == "Reset your password"
    assert step(client, root, "email_template", "password_reset", vid, "submit").status_code == 200
    frozen = client.patch(
        f"{versions_url('email_template', 'password_reset')}{vid}/",
        data={"payload": {"subject": "Changed after submission"}},
        content_type="application/json",
        **root,
    )
    assert frozen.status_code == 409 and frozen.json()["code"] == "not_draft"
    assert step(client, root, "email_template", "password_reset", vid, "reject").status_code == 400  # no reason
    rejected = step(client, root, "email_template", "password_reset", vid, "reject", {"reason": "Too short."})
    assert rejected.json()["status"] == "rejected" and rejected.json()["rejection_reason"] == "Too short."
    assert step(client, root, "email_template", "password_reset", vid, "submit").json()["code"] == "not_draft"


def test_the_database_keeps_a_submitted_version_immutable_and_never_deleted(client, root):
    created = post(
        client, versions_url("email_template", "password_reset"), root, {"payload": {"subject": "Reset it"}}
    ).json()
    step(client, root, "email_template", "password_reset", created["id"], "submit")
    with pytest.raises(Exception, match="immutable"), transaction.atomic():
        ContentVersion.objects.filter(pk=created["id"]).update(payload={"subject": "x", "body": "y"})
    with pytest.raises(Exception, match="never deleted"), transaction.atomic():
        ContentVersion.objects.filter(pk=created["id"]).delete()
    assert ContentVersion.objects.get(pk=created["id"]).payload["subject"] == "Reset it"


def test_a_second_approver_is_required_when_configured(client, root, second_root, settings):
    settings.MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED = True
    vid = post(
        client, versions_url("email_template", "password_reset"), root, {"payload": {"subject": "Reset it"}}
    ).json()["id"]
    step(client, root, "email_template", "password_reset", vid, "submit")
    own = step(client, root, "email_template", "password_reset", vid, "approve")
    assert own.status_code == 403 and own.json()["code"] == "second_approver_required"
    _other, other_headers = second_root
    other = step(client, other_headers, "email_template", "password_reset", vid, "approve")
    assert other.status_code == 200 and other.json()["approved_by"]["email"] == "second@content.test"


def test_an_admin_who_edited_the_draft_is_not_a_second_approver(client, root, second_root, settings):
    """Review batch 43: the second admin rewrote the draft, the first submitted
    it, and the second approved their own wording."""
    settings.MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED = True
    vid = post(
        client, versions_url("email_template", "password_reset"), root, {"payload": {"subject": "Reset it"}}
    ).json()["id"]
    _other, other_headers = second_root
    edited = client.patch(
        f"{versions_url('email_template', 'password_reset')}{vid}/",
        data={"payload": {"subject": "Wording the approver chose"}},
        content_type="application/json",
        **other_headers,
    )
    assert edited.status_code == 200, edited.content
    step(client, root, "email_template", "password_reset", vid, "submit")
    approved = step(client, other_headers, "email_template", "password_reset", vid, "approve")
    assert approved.status_code == 403 and approved.json()["code"] == "second_approver_required"


# ── Consent texts: new versions only ─────────────────────────────────────────

CONSENT = {
    "version": "2026-12-10",
    "title_en": "Emails to your family",
    "title_ur": "آپ کے خاندان کو ای میلز",
    "text_en": "If a reading shows a serious problem, MomCare may email the family members you name.",
    "text_ur": "اگر کسی ریڈنگ میں سنگین مسئلہ ہو تو مام کیئر آپ کے بتائے ہوئے خاندان کے افراد کو ای میل کر سکتا ہے۔",
}


@pytest.fixture
def app_mother(db, auth):
    user = User.objects.create_user(
        email="mother@content.test",
        password=DEFAULT_PASSWORD,
        first_name="Ayesha",
        last_name="Bibi",
        role=Role.objects.get(code=settings.ROLE_PATIENT),
        is_email_verified=True,
    )
    return auth(user.email)


def test_a_consent_text_is_published_as_a_new_version_and_never_changes(client, root, app_mother):
    reused = post(
        client, versions_url("consent_text", "family_alerts"), root, {"payload": {**CONSENT, "version": "2026-12-01"}}
    )
    assert reused.status_code == 400 and "already exists" in reused.json()["version"][0]
    vid = publish_new(client, root, "consent_text", "family_alerts", CONSENT)

    public = client.get("/api/meta/consent-texts/", {"purpose": "family_alerts", "language": "ur"})
    assert public.status_code == 200  # no sign-in: she reads it before signing up
    [row] = public.json()["results"]
    assert row["current_version"] == "2026-12-10"
    assert [(v["version"], v["source"], v["current"]) for v in row["versions"]] == [
        ("2026-12-01", "app", False),
        ("2026-12-10", "server", True),
    ]
    assert row["versions"][0]["text"] is None and row["versions"][1]["text"] == CONSENT["text_ur"]

    mine = {r["purpose"]: r for r in client.get("/api/my-consents/", **app_mother).json()["results"]}
    assert mine["family_alerts"]["current_text_version"] == "2026-12-10"
    agreed = client.put(
        "/api/my-consents/family_alerts/",
        data={"status": "granted", "text_version": "2026-12-10"},
        content_type="application/json",
        **app_mother,
    )
    assert agreed.status_code == 200 and agreed.json()["text_version"] == "2026-12-10"

    edit = client.patch(
        f"{versions_url('consent_text', 'family_alerts')}{vid}/",
        data={"payload": {"text_en": "Different words"}},
        content_type="application/json",
        **root,
    )
    assert edit.status_code == 409 and edit.json()["code"] == "not_draft"
    retire = step(client, root, "consent_text", "family_alerts", vid, "retire")
    assert retire.status_code == 409 and retire.json()["code"] == "not_retirable"
    with pytest.raises(Exception, match="immutable"), transaction.atomic():
        ContentVersion.objects.filter(pk=vid).update(payload={**CONSENT, "text_en": "Rewritten"})
    with pytest.raises(Exception, match="never withdrawn"), transaction.atomic():
        ContentVersion.objects.filter(pk=vid).update(status="retired")
    again = post(client, versions_url("consent_text", "family_alerts"), root, {"payload": CONSENT})
    assert again.status_code == 400 and "already exists" in again.json()["version"][0]
    assert client.get("/api/meta/consent-texts/", {"purpose": "nope"}).status_code == 400


def test_the_app_config_reports_a_published_consent_version(client, root):
    # /api/app/config/ read the code's list only and kept reporting 2026-12-01 after a publish,
    # while /my-consents/ and /meta/consent-texts/ said the new one (11 Dec 2026).
    publish_new(client, root, "consent_text", "document_storage", {**CONSENT, "version": "v9"})
    config = client.get("/api/app/config/").json()
    assert config["consent_text_versions"]["document_storage"] == "v9"
    assert config["consent_text_versions"]["family_alerts"] == "2026-12-01"


def test_a_second_consent_version_becomes_current_and_the_first_stays(client, root):
    publish_new(client, root, "consent_text", "document_storage", {**CONSENT, "version": "v2"})
    publish_new(client, root, "consent_text", "document_storage", {**CONSENT, "version": "v3"})
    [row] = client.get("/api/meta/consent-texts/", {"purpose": "document_storage"}).json()["results"]
    assert [v["version"] for v in row["versions"]] == ["2026-12-01", "v2", "v3"]
    assert row["current_version"] == "v3" and row["versions"][1]["text_en"] == CONSENT["text_en"]
    assert ContentVersion.objects.filter(key="document_storage", status="published").count() == 2


# ── Crisis helplines: reviewed content, nothing seeded ───────────────────────

HELPLINES = {
    "text_en": "If you are in danger or thinking of harming yourself, call one of these numbers now.",
    "text_ur": "اگر آپ خطرے میں ہیں یا خود کو نقصان پہنچانے کا سوچ رہی ہیں تو ابھی ان میں سے کسی نمبر پر کال کریں۔",
    "lines": [{"name": "Example Helpline", "number": "+92 300 0000000", "hours": "24 hours"}],
    "source_name": "Placeholder entry for the test suite",
    "verified_on": "2026-12-01",
}


def test_crisis_helplines_are_reviewed_content_with_no_seed(client, root, make_hospital, auth):
    hospital = make_hospital("Helpline Hospital")
    staff = auth(hospital.admin.email)
    assert client.get("/api/meta/crisis-helplines/", {"country": "PK"}).status_code == 401
    assert client.get("/api/meta/crisis-helplines/", {"country": "PK"}, **staff).json()["helplines"] is None

    bad_country = post(client, versions_url("crisis_helpline", "ZZ"), root, {"payload": HELPLINES})
    assert bad_country.status_code == 400 and bad_country.json()["code"] == "unknown_key"
    bad_number = post(
        client,
        versions_url("crisis_helpline", "PK"),
        root,
        {"payload": {**HELPLINES, "lines": [{"name": "X", "number": "call 1234"}]}},
    )
    assert bad_number.status_code == 400 and "lines[0].number" in bad_number.json()
    future = post(
        client, versions_url("crisis_helpline", "PK"), root, {"payload": {**HELPLINES, "verified_on": "2999-01-01"}}
    )
    assert future.status_code == 400 and "verified_on" in future.json()

    publish_new(client, root, "crisis_helpline", "PK", HELPLINES)
    body = client.get("/api/meta/crisis-helplines/", {"country": "PK", "language": "ur"}, **staff).json()
    assert body["country_code"] == "PK"
    assert body["helplines"]["lines"][0]["number"] == "+92 300 0000000"
    assert body["helplines"]["text"] == HELPLINES["text_ur"] and body["helplines"]["verified_on"] == "2026-12-01"
    keys = client.get(f"{CONSOLE}/?type=crisis_helpline", **root).json()["results"]
    assert [row["key"] for row in keys] == ["PK"] and keys[0]["label"] == "Pakistan"


# ── Fixed query counts ───────────────────────────────────────────────────────


def _queries(client, path, headers, params=None) -> int:
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(path, params or {}, **headers).status_code == 200
    return len(ctx.captured_queries)


def test_the_console_lists_have_a_fixed_query_count(client, root, root_user):
    def add(n: int, start: int) -> None:
        for i in range(start, start + n):
            ContentVersion.objects.create(
                kind="email_template",
                key="password_reset",
                number=i,
                payload={"subject": "s", "body": "b {links}"},
                created_by=root_user,
                submitted_by=root_user,
            )

    add(2, 1)
    small = (
        _queries(client, f"{versions_url('email_template', 'password_reset')}", root),
        _queries(client, f"{CONSOLE}/", root, {"type": "email_template"}),
        _queries(client, f"{CONSOLE}/", root),
        _queries(client, "/api/meta/consent-texts/", {}),
    )
    add(8, 3)
    large = (
        _queries(client, f"{versions_url('email_template', 'password_reset')}", root),
        _queries(client, f"{CONSOLE}/", root, {"type": "email_template"}),
        _queries(client, f"{CONSOLE}/", root),
        _queries(client, "/api/meta/consent-texts/", {}),
    )
    assert small == large
