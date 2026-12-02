"""Phase 15: the approved-model list -- a model and firmware are validated
only with linked evidence, through the console, with an audit trail."""

import pytest
from django.conf import settings

from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.platform_admin.models import PlatformAuditLog
from momcare_platform.modules.pregnancy.vitals.models import Device, DeviceModel, DeviceModelValidation
from momcare_platform.modules.pregnancy.vitals.tests.api.test_phase15_calibration import _bulk_checks

pytestmark = pytest.mark.django_db

PLATFORM = "/api/platform-admin/device-models/"
STUDY = {
    "firmware_version": "2.4.1",
    "evidence_kind": "published_study",
    "evidence_reference": "Author A, Author B. Validation of the Pulse 3 band. J Hypertens 2026;1:1-9. doi:10/xyz",
    "vitals_covered": ["blood_pressure", "heart_rate"],
    "note": "Tested on firmware 2.4.1 in 90 pregnant women, including pre-eclampsia.",
}


def _audit(action):
    with bypass_rls():
        return list(PlatformAuditLog.objects.filter(action=action))


@pytest.fixture
def model(db):
    return DeviceModel.objects.create(manufacturer="Acme", model_name="Pulse 3")


def _grant(client, model, headers, **overrides):
    return client.post(
        f"{PLATFORM}{model.id}/validations/",
        data={**STUDY, **overrides},
        content_type="application/json",
        **headers,
    )


def test_a_published_study_validates_one_firmware_and_is_audited(client, model, platform_admin):
    response = _grant(client, model, platform_admin)
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["is_active"] and body["firmware_version"] == "2.4.1" and body["evidence_summary"] == {}
    assert body["vitals_covered"] == ["blood_pressure", "heart_rate"]
    model.refresh_from_db()
    assert model.clinically_validated and model.validated_firmware == ["2.4.1"]
    detail = client.get(f"{PLATFORM}{model.id}/", **platform_admin).json()
    assert detail["is_approved"] and detail["active_validations"] == 1
    (row,) = _audit("device_model.validate")
    assert row.target_type == "device_model" and row.metadata["firmware_version"] == "2.4.1"

    listed = client.get(f"{PLATFORM}{model.id}/validations/", **platform_admin).json()
    assert listed["count"] == 1 and listed["results"][0]["validated_by_email"] == "platform@band.test"

    duplicate = _grant(client, model, platform_admin)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "already_validated"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"evidence_reference": "on file"}, "evidence_reference_required"),
        ({"note": "ok"}, "note_required"),
    ],
)
def test_a_study_must_be_named_and_explained(client, model, platform_admin, overrides, code):
    response = _grant(client, model, platform_admin, **overrides)
    assert response.status_code == 400 and response.json()["code"] == code
    model.refresh_from_db()
    assert not model.clinically_validated and not DeviceModelValidation.objects.exists()


def test_bad_input_is_refused(client, model, platform_admin):
    assert _grant(client, model, platform_admin, firmware_version="2.4.1 <b>").status_code == 400
    assert _grant(client, model, platform_admin, evidence_kind="vendor_says_so").status_code == 400
    assert _grant(client, model, platform_admin, vitals_covered=["glucose"]).status_code == 400
    model.is_active = False
    model.save()
    retired = _grant(client, model, platform_admin)
    assert retired.status_code == 400 and retired.json()["code"] == "model_retired"


def test_revoking_takes_the_model_off_the_list(client, model, platform_admin):
    validation_id = _grant(client, model, platform_admin).json()["id"]
    url = f"{PLATFORM}{model.id}/validations/{validation_id}/revoke/"
    assert client.post(url, data={"reason": "x"}, content_type="application/json", **platform_admin).status_code == 400
    revoked = client.post(
        url, data={"reason": "Firmware recalled by the vendor."}, content_type="application/json", **platform_admin
    )
    assert revoked.status_code == 200 and revoked.json()["is_active"] is False
    model.refresh_from_db()
    assert not model.clinically_validated and model.validated_firmware == []
    again = client.post(url, data={"reason": "Twice over."}, content_type="application/json", **platform_admin)
    assert again.status_code == 409
    assert len(_audit("device_model.revoke_validation")) == 1
    # A fresh validation may follow a revoked one.
    assert _grant(client, model, platform_admin).status_code == 201
    other = DeviceModel.objects.create(manufacturer="Acme", model_name="Other")
    wrong_model = f"{PLATFORM}{other.id}/validations/{validation_id}/revoke/"
    assert (
        client.post(wrong_model, data={"reason": "Wrong model."}, content_type="application/json", **platform_admin)
    ).status_code == 404


def test_calibration_evidence_must_have_passed(client, cal, platform_admin):
    refused = _grant(client, cal.model, platform_admin, evidence_kind="calibration_report", evidence_reference="")
    assert refused.status_code == 409
    body = refused.json()
    assert body["code"] == "evidence_not_passing" and body["report"]["screening_result"] == "insufficient_data"
    assert not DeviceModelValidation.objects.exists()

    _bulk_checks(cal.hospital.org, cal.device, cal.model, women=85, per_woman=3, sd=12.0, bias=0.0)
    failing = _grant(client, cal.model, platform_admin, evidence_kind="calibration_report")
    assert failing.status_code == 409 and failing.json()["report"]["screening_result"] == "fail"


def test_a_passing_calibration_report_is_frozen_onto_the_validation(client, cal, platform_admin):
    _bulk_checks(cal.hospital.org, cal.device, cal.model, women=85, per_woman=3, sd=3.0, bias=1.0)
    granted = _grant(client, cal.model, platform_admin, evidence_kind="calibration_report", evidence_reference="")
    assert granted.status_code == 201, granted.content
    summary = granted.json()["evidence_summary"]
    assert summary["screening_result"] == "pass" and summary["counts"]["bp_pairs"] == 255
    assert summary["counts"]["hospitals"] == 1

    # Her band on that firmware now produces verified readings.
    Device.objects.filter(pk=cal.device.pk).update(firmware="2.4.1")
    mine = client.get("/api/my-device/", **cal.mine).json()
    assert mine["warning"] is None and mine["device"]["unverified_device"] is False


def test_only_the_platform_admin_runs_the_list(client, model, make_hospital, make_staff, auth):
    hospital = make_hospital("Approvals Hospital")
    make_staff(hospital.org, settings.ROLE_PROVIDER, "provider@approvals.test")
    for headers in (auth(hospital.admin.email), auth("provider@approvals.test")):
        assert _grant(client, model, headers).status_code == 403
        assert client.get(f"{PLATFORM}{model.id}/validations/", **headers).status_code == 403
    assert not DeviceModelValidation.objects.exists()


def test_catalogue_changes_are_audited(client, platform_admin):
    created = client.post(
        PLATFORM,
        data={"manufacturer": "Audit Co", "model_name": "Band 1"},
        content_type="application/json",
        **platform_admin,
    ).json()
    client.patch(f"{PLATFORM}{created['id']}/", data={"notes": "x"}, content_type="application/json", **platform_admin)
    assert client.delete(f"{PLATFORM}{created['id']}/", **platform_admin).status_code == 204
    actions = {row.action for row in _audit("device_model.create") + _audit("device_model.update")}
    actions |= {row.action for row in _audit("device_model.delete")}
    assert actions == {"device_model.create", "device_model.update", "device_model.delete"}
