"""The API-check seed is a development tool: it must refuse to run on a real deployment."""

import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.django_db


def test_refuses_with_debug_off(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError):
        call_command("seed_api_check")


def test_seeds_once_and_is_idempotent(settings):
    settings.DEBUG = True
    first, second = StringIO(), StringIO()
    call_command("seed_api_check", stdout=first)
    call_command("seed_api_check", stdout=second)
    a, b = json.loads(first.getvalue()), json.loads(second.getvalue())
    assert a["vars"]["patient_id"] == b["vars"]["patient_id"]
    assert a["vars"]["pregnancy_id"] and a["vars"]["alert_id"]
    assert set(a["logins"]) == {
        "hospital_admin",
        "provider",
        "nurse",
        "care_manager",
        "platform_admin",
        "patient",
        # Phase 10A: the NGO portal's two roles.
        "ngo_admin",
        "ngo_coordinator",
        # Phase 11: the second hospital that accepts a transfer.
        "receiving_admin",
        # Phase 18: the mother after her birth (her birth record in the app).
        "postnatal_mother",
        # Phase 19: her husband, following her in the family app.
        "family_member",
        # Phase 21: the NGO's field worker, in the field app.
        "field_worker",
    }
    # Phase 21: the second run registers no woman, visit, referral or survey twice.
    for key in (
        "community_member_id",
        "home_visit_id",
        "community_referral_id",
        "community_referral_enrol_id",
        "ngo_referral_cancel_id",
        "survey_id",
        "ngo_checklist_id",
    ):
        assert a["vars"][key] and a["vars"][key] == b["vars"][key], key
    # Phase 22: the second run adds no second ambulance, crew member, SOS case,
    # supply item or emergency referral (and receives the seed's stock once).
    for key in ("crew_ambulance_id", "seed_crew_member_id", "crew_case_id", "supply_item_id", "emergency_referral_id"):
        assert a["vars"][key] and a["vars"][key] == b["vars"][key], key
    from django.apps import apps  # noqa: PLC0415

    movements = apps.get_model("supplies", "StockMovement").objects.filter(item_id=a["vars"]["supply_item_id"])
    assert movements.count() == 1
    # Phase 20: the second run adds no second support request or announcement.
    for key in ("support_ticket_id", "closable_ticket_id", "redact_message_id", "announcement_id"):
        assert a["vars"][key] == b["vars"][key], key
    # Phase 19: the second run adds no second grant, invitation or video call.
    for key in ("family_grant_id", "family_invite_id", "video_slot_id", "video_appointment_id"):
        assert a["vars"][key] == b["vars"][key], key
    # Phase 18: the second run adds no second birth, baby or screening.
    for key in ("pnc_pregnancy_id", "newborn_id", "screening_id", "discharge_pregnancy_id"):
        assert a["vars"][key] == b["vars"][key], key
    # Phase 11: the second run refers no woman twice.
    for key in ("receiving_hospital_id", "transfer_patient_id", "cancel_transfer_id", "decline_transfer_id"):
        assert a["vars"][key] == b["vars"][key], key
    # Phase 10A: the second run adds no second NGO, band or application.
    assert a["vars"]["band_ngo_id"] == b["vars"]["band_ngo_id"]
    assert a["vars"]["band_application_id"] == b["vars"]["band_application_id"]
    assert a["vars"]["ngo_review_id"] == b["vars"]["ngo_review_id"]
