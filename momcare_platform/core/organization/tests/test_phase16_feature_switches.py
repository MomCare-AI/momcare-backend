"""Feature switches per hospital (Phase 16, design X6/A2): the catalogue, the
"no row = on" semantics, locked safety features, the console endpoints (audited)
and the hospital's read-only view."""

from __future__ import annotations

import pytest
from django.conf import settings

from momcare_platform.conftest import DEFAULT_PASSWORD
from momcare_platform.core.common.gating import FeatureDisabled, require_feature
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.organization import features
from momcare_platform.core.organization.models import ModuleRegistry
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.core.users.models import Role, User

pytestmark = pytest.mark.django_db

CONSOLE = "/api/platform-admin"
# Design X6: never switchable.
DESIGN_LOCKED = {
    "sign_in",
    "patients",
    "readings",
    "risk_scoring",
    "alerts",
    "symptom_reports",
    "emergencies",
    "emergency_contacts",
    "consents",
    "data_rights",
    "notifications",
    # Phase 18 (design C3): the birth, postnatal care and discharge are the
    # episode itself ("Feature key: none ... locked").
    "postnatal_care",
}


@pytest.fixture
def root(auth):
    admin = User.objects.create_user(
        email="root@momcare.test",
        password=DEFAULT_PASSWORD,
        role=Role.objects.get(code=settings.ROLE_PLATFORM_ADMIN),
        is_email_verified=True,
    )
    return auth(admin.email)


@pytest.fixture
def hospitals(make_hospital, make_staff, auth):
    a = make_hospital("Switch Hospital")
    b = make_hospital("Other Hospital")
    provider = make_staff(a.org, settings.ROLE_PROVIDER, "provider@switch.test")
    return a, b, auth(a.admin.email), auth(provider.email)


def put(client, url, headers, body):
    return client.put(url, data=body, content_type="application/json", **headers)


def test_the_catalogue_locks_exactly_the_safety_features():
    assert features.LOCKED_KEYS == DESIGN_LOCKED
    keys = [f.key for f in features.FEATURES]
    assert len(keys) == len(set(keys))
    for feature in features.FEATURES:
        assert all(parent in features.BY_KEY for parent in feature.depends_on)
    for existing in (
        "nutrition",
        "meal_photo_ai",
        "lab_documents",
        "ai_summary",
        "ai_care_plans",
        "appointments",
        "population_insight",
        "report_exports",
        "ngo_band_applications",
        "antenatal_visits",
    ):
        assert existing in features.SWITCHABLE_KEYS


def test_no_row_is_on_a_false_row_is_off_and_dependencies_follow(hospitals):
    a, b, _admin, _provider = hospitals
    assert all(features.features_for(a.org.pk).values())
    ModuleRegistry.objects.create(organization=a.org, module_key="nutrition", display_name="x", is_active=False)
    assert features.is_enabled("nutrition", a.org.pk) is False
    assert features.is_enabled("meal_photo_ai", a.org.pk) is False  # depends on nutrition
    assert features.is_enabled("nutrition", b.org.pk) is True
    with pytest.raises(FeatureDisabled):
        require_feature("nutrition", a.org.pk)
    # No hospital: nothing to switch.
    assert features.is_enabled("nutrition", None) is True


def test_a_locked_key_reads_on_even_if_a_row_says_off(hospitals):
    a, *_ = hospitals
    ModuleRegistry.objects.create(organization=a.org, module_key="alerts", display_name="x", is_active=False)
    assert features.is_enabled("alerts", a.org.pk) is True


def test_saving_a_switch_clears_the_cache_at_once(hospitals):
    a, *_ = hospitals
    assert features.is_enabled("appointments", a.org.pk) is True  # cached now
    ModuleRegistry.objects.create(organization=a.org, module_key="appointments", display_name="x", is_active=False)
    assert features.is_enabled("appointments", a.org.pk) is False


def test_console_switches_a_feature_off_with_a_reason_and_audits_it(client, root, hospitals, auth):
    a, b, admin, provider = hospitals
    auth_b = auth(b.admin.email)
    url = f"{CONSOLE}/hospitals/{a.org.pk}/features/appointments/"
    response = put(client, url, root, {"enabled": False, "reason": "Clinic closed for renovation."})
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["enabled"] is False and body["effective"] is False and body["reason"].startswith("Clinic closed")
    assert body["changed_by"] == "root@momcare.test"
    with bypass_rls():
        log = PlatformAuditLog.objects.get(action="hospital.feature_disabled")
    assert log.organization_id == a.org.pk and log.metadata == {"feature": "appointments", "from": True, "to": False}

    # Every staff member of the hospital reads it (the portal decides its screens from it).
    for headers in (admin, provider):
        mine = client.get("/api/organization/me/features/", **headers).json()
        row = next(r for r in mine["features"] if r["key"] == "appointments")
        assert row["enabled"] is False and row["reason"] == "Clinic closed for renovation."
        assert "changed_by" not in row
        assert mine["enabled"]["appointments"] is False and mine["enabled"]["alerts"] is True
    # The staff /auth/me is the live portal's contract: unchanged, no features key.
    assert "features" not in client.get("/api/auth/me/", **provider).json()
    # Another hospital's staff see their own switches only.
    assert client.get("/api/organization/me/features/", **auth_b).json()["enabled"]["appointments"] is True

    # Back on.
    response = put(client, url, root, {"enabled": True})
    assert response.status_code == 200 and response.json()["enabled"] is True
    assert features.is_enabled("appointments", a.org.pk) is True
    catalogue = client.get(f"{CONSOLE}/features/", **root).json()
    assert catalogue["count"] == len(features.FEATURES)


def test_every_locked_feature_refuses_to_switch_off(client, root, hospitals):
    a, *_ = hospitals
    for key in sorted(features.LOCKED_KEYS):
        response = put(
            client, f"{CONSOLE}/hospitals/{a.org.pk}/features/{key}/", root, {"enabled": False, "reason": "try"}
        )
        assert response.status_code == 400, key
        assert response.json()["code"] == "feature_locked"
    assert not ModuleRegistry.objects.filter(organization=a.org).exists()


def test_switching_off_needs_a_reason_unknowns_are_404(client, root, hospitals):
    a, *_ = hospitals
    base = f"{CONSOLE}/hospitals/{a.org.pk}/features"
    assert put(client, f"{base}/nutrition/", root, {"enabled": False}).json()["code"] == "reason_required"
    assert put(client, f"{base}/teleportation/", root, {"enabled": False, "reason": "x"}).status_code == 404
    missing = "00000000-0000-0000-0000-000000000000"
    assert (
        put(client, f"{CONSOLE}/hospitals/{missing}/features/nutrition/", root, {"enabled": True}).status_code == 404
    )
    assert put(client, f"{base}/nutrition/", root, {"enabled": True, "extra": 1}).status_code == 400


def test_only_the_platform_admin_switches(client, hospitals):
    a, _b, admin, provider = hospitals
    url = f"{CONSOLE}/hospitals/{a.org.pk}/features/nutrition/"
    for headers in (admin, provider):
        assert put(client, url, headers, {"enabled": False, "reason": "x"}).status_code == 403
        assert client.get(f"{CONSOLE}/features/", **headers).status_code == 403
    assert not ModuleRegistry.objects.filter(organization=a.org).exists()


def test_hospital_list_of_features_in_the_console(client, root, hospitals):
    a, *_ = hospitals
    body = client.get(f"{CONSOLE}/hospitals/{a.org.pk}/features/", **root).json()
    assert body["organization_name"] == "Switch Hospital"
    keys = [row["key"] for row in body["features"]]
    assert keys == [f.key for f in features.FEATURES]
    assert all(row["enabled"] for row in body["features"])
