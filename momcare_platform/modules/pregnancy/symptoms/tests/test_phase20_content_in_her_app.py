"""Phase 20 (design A4/X10) where content reaches her app and the alert path:
danger-sign wording overrides (labels and advice only; codes and severities
locked), the crisis helplines after a self-harm answer, and alert / family
emails that no published content can change."""

from __future__ import annotations

import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.content.models import ContentVersion
from momcare_platform.core.users.models import Role, User
from momcare_platform.modules.pregnancy.alerts.models import Alert
from momcare_platform.modules.pregnancy.alerts.tests import test_phase7_alert_emails as phase7
from momcare_platform.modules.pregnancy.symptoms import catalogue

pytestmark = pytest.mark.django_db

# Phase 7's alert-email world (a doctor, her family contact) and its settings.
world = phase7.world
emails_on = phase7.emails_on

CONSOLE = "/api/platform-admin/content"


@pytest.fixture
def root_user(db):
    return User.objects.create_user(
        email="root@danger.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )


@pytest.fixture
def root(root_user, auth):
    return auth(root_user.email)


def post(client, path, headers, body=None):
    return client.post(path, data=body or {}, content_type="application/json", **headers)


def publish_new(client, headers, kind, key, payload):
    created = post(client, f"{CONSOLE}/{kind}/{key}/versions/", headers, {"payload": payload})
    assert created.status_code == 201, created.content
    for name in ("submit", "approve", "publish"):
        response = post(client, f"{CONSOLE}/{kind}/{key}/versions/{created.json()['id']}/{name}/", headers)
        assert response.status_code == 200, (name, response.content)
    return created.json()["id"]


# ── Danger-sign wording ──────────────────────────────────────────────────────


def test_a_reworded_label_and_advice_reach_her_app_but_never_the_alert(client, clinic, root):
    publish_new(client, root, "danger_sign_text", "vaginal_bleeding", {"label_en": "Bleeding from the vagina"})
    publish_new(
        client,
        root,
        "danger_sign_text",
        "advice-emergency",
        {"text_en": "Go to the hospital straight away, day or night. Your care team knows."},
    )
    signs = {s["code"]: s for s in client.get("/api/meta/danger-signs/", **clinic.mother_auth).json()["signs"]}
    assert signs["vaginal_bleeding"]["label_en"] == "Bleeding from the vagina"
    assert signs["vaginal_bleeding"]["label_ur"] == catalogue.SIGNS_BY_CODE["vaginal_bleeding"].label_ur
    assert signs["vaginal_bleeding"]["severity"] == "emergency"  # never from content

    report = post(client, "/api/my-symptoms/", clinic.mother_auth, {"signs": ["vaginal_bleeding"]}).json()
    assert report["signs"][0]["label_en"] == "Bleeding from the vagina"
    assert report["advice"]["en"] == "Go to the hospital straight away, day or night. Your care team knows."
    # The alert is a clinical record and feeds the locked alert email: the code's label.
    alert = Alert.objects.get(pregnancy=clinic.pregnancy, source=Alert.SOURCE_SYMPTOM)
    assert alert.level == Alert.LEVEL_HIGH
    assert "Vaginal bleeding" in alert.reason_text and "Bleeding from the vagina" not in alert.reason_text
    # Her feed's notice reads the published advice.
    feed = client.get("/api/my-notifications/", **clinic.mother_auth).json()["results"]
    assert any(n["message"].startswith("Go to the hospital straight away") for n in feed)


@pytest.mark.parametrize("locked", ["severity", "code", "source", "phases"])
def test_codes_severities_sources_and_phases_are_locked(client, root, locked):
    response = post(
        client,
        f"{CONSOLE}/danger_sign_text/vaginal_bleeding/versions/",
        root,
        {"payload": {locked: "urgent"}},
    )
    assert response.status_code == 400 and "locked" in response.json()[locked][0]


def test_unknown_danger_sign_keys_and_wrong_fields_are_refused(client, root):
    assert (
        post(client, f"{CONSOLE}/danger_sign_text/made_up_sign/versions/", root, {"payload": {}}).json()["code"]
        == "unknown_key"
    )
    wrong = post(client, f"{CONSOLE}/danger_sign_text/advice-urgent/versions/", root, {"payload": {"label_en": "x"}})
    assert wrong.status_code == 400 and "label_en" in wrong.json()


# ── Crisis helplines after a self-harm answer ────────────────────────────────


def test_her_crisis_support_shows_her_countrys_approved_helplines(client, clinic, root):
    clinic.a.org.country_code = "PK"
    clinic.a.org.save()
    epds_self_harm = [0, 0, 3, 0, 3, 3, 3, 3, 3, 1]
    first = post(
        client,
        "/api/my-mental-health-screenings/",
        clinic.mother_auth,
        {"instrument": "epds", "answers": epds_self_harm},
    ).json()
    assert first["support"]["helplines"] is None  # nothing seeded: her hospital's phone only
    assert first["support"]["crisis_text"]["en"]
    publish_new(
        client,
        root,
        "crisis_helpline",
        "PK",
        {
            "text_en": "If you are in danger, call one of these numbers now.",
            "text_ur": "اگر آپ خطرے میں ہیں تو ابھی ان میں سے کسی نمبر پر کال کریں۔",
            "lines": [{"name": "Example Helpline", "number": "0000 000000"}],
            "source_name": "Placeholder for the test suite",
            "verified_on": "2026-12-01",
        },
    )
    second = post(
        client,
        "/api/my-mental-health-screenings/",
        clinic.mother_auth,
        {"instrument": "epds", "answers": epds_self_harm},
    ).json()
    assert second["support"]["helplines"]["lines"] == [
        {"name": "Example Helpline", "number": "0000 000000", "hours": "", "note": ""}
    ]
    own = client.get("/api/meta/crisis-helplines/", **clinic.mother_auth).json()
    assert own["country_code"] == "PK" and own["helplines"]["text_en"].startswith("If you are in danger")


# ── No content reaches an alert or family email ─────────────────────────────


def test_no_published_content_can_change_an_alert_or_family_email(
    world, root_user, django_capture_on_commit_callbacks
):
    from momcare_platform.core.common import email_templates  # noqa: PLC0415

    # Forced straight into the database, past every API check: one "published"
    # version for every locked name and every overridable email.
    for number, key in enumerate([*email_templates.LOCKED_EMAIL_KEYS, *email_templates.TEMPLATES], start=1):
        ContentVersion.objects.create(
            kind="email_template",
            key=key,
            number=number,
            payload={"subject": "OVERRIDDEN", "body": "OVERRIDDEN"},
            status="published",
            created_by=root_user,
        )
    phase7.consent(world)
    phase7.raise_high(world, django_capture_on_commit_callbacks)
    doctor_email = phase7.sent_to(world.doctor.email)
    family_email = phase7.sent_to("bilal@family.test")
    assert doctor_email and family_email
    for message in [*doctor_email, *family_email]:
        assert "OVERRIDDEN" not in message.subject and "OVERRIDDEN" not in message.body
