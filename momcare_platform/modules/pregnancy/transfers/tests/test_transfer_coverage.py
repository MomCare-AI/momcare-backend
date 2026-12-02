"""Two guards that keep the transfer correct as the schema grows.

- Every table that carries its **own** organization column for rows of her
  record is either moved by the acceptance or deliberately kept with the
  sender. A new such table added later fails here until somebody decides,
  instead of silently staying in the old hospital's tenant.
- A live alert, once transferred, climbs on the *receiver's* clock.
"""

from __future__ import annotations

from datetime import timedelta

from django.apps import apps
from django.db import connection, models
from django.utils import timezone

from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.alerts.services import escalate_due_alerts
from momcare_platform.modules.pregnancy.transfers import services
from momcare_platform.modules.pregnancy.transfers.tests.conftest import post

PATIENT_MODELS = {("patients", "Patient"), ("patients", "Pregnancy")}


def _has_org_column(model) -> bool:
    return any(
        isinstance(f, models.ForeignKey)
        and f.related_model._meta.label == "organization.Organization"
        and f.name == "organization"
        for f in model._meta.get_fields()
    )


def _points_at(model, targets: set[tuple[str, str]]) -> bool:
    return any(
        isinstance(f, models.ForeignKey | models.OneToOneField)
        and (f.related_model._meta.app_label, f.related_model._meta.object_name) in targets
        for f in model._meta.get_fields()
        if not f.auto_created or f.concrete
    )


def test_every_denormalised_table_of_her_record_is_decided():
    moved = {(a, m) for a, m, _ in services._DENORMALISED} | {(a, m) for a, m, *_ in services._DENORMALISED_VIA}
    derived = {(a, m) for a, m, _ in services.DERIVED_BY_DATABASE}
    decided = moved | derived | set(services.KEPT_WITH_SENDER)
    undecided = []
    for model in apps.get_models():
        key = (model._meta.app_label, model._meta.object_name)
        if key in PATIENT_MODELS or model._meta.app_label == "transfers" or not _has_org_column(model):
            continue
        # Holds her rows: points at her patient/pregnancy, or at a moved row.
        # Phase 13: a row reached through a database-derived table (an alert's
        # event) holds her data too.
        if _points_at(model, PATIENT_MODELS | moved | derived) and key not in decided:
            undecided.append(key)
    assert not undecided, f"decide whether a transfer moves these: {undecided}"


def test_a_transferred_alert_climbs_on_the_receivers_clock(world, client, completed):
    alert = Alert.objects.get(pregnancy=world.pregnancy, source="vitals")
    started = alert.ladder_started_at
    assert started is not None
    assert alert.tier == 2  # tier 1 is empty: her new care team is not assigned yet
    # Raised long ago at the sender: on the old clock it would be due at the
    # administrator rung already. On the receiver's, it is not -- yet.
    Alert.objects.filter(pk=alert.pk).update(raised_at=timezone.now() - timedelta(hours=5))
    assert escalate_due_alerts(now=started + timedelta(minutes=1)) == 0
    assert escalate_due_alerts(now=started + timedelta(minutes=16)) == 1
    alert.refresh_from_db()
    assert alert.tier == 3
    climb = AlertEvent.objects.filter(alert=alert, kind=AlertEvent.KIND_ESCALATED).latest("created_at")
    assert "administrator" in climb.detail
    # Told the receiver's administrator, never the sender's.
    from momcare_platform.core.notifications.models import Notification  # noqa: PLC0415

    told = Notification.objects.filter(related_object_id=alert.id, notification_type=Notification.TYPE_ALERT_ESCALATED)
    assert told.filter(recipient=world.receiver.admin).exists()
    assert not told.filter(recipient=world.sender.admin, created_at__gte=started).exists()


def test_a_transfer_refuses_to_finish_if_a_copy_did_not_move(world, client, requested):
    """Fault injection kept as a test: without the cascade trigger the readings
    would stay in the sender's tenant; the acceptance checks and rolls back."""
    with connection.cursor() as cursor:
        # Fire the test's pending deferred FK checks first: ALTER TABLE refuses
        # to run while a table has pending trigger events.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE patients_patient DISABLE TRIGGER cascade_tenant_columns")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    try:
        response = post(
            client,
            f"/api/patient-transfers/{requested['id']}/accept/",
            world.receiver_auth,
            {"location": str(world.r_branch.id)},
        )
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute("ALTER TABLE patients_patient ENABLE TRIGGER cascade_tenant_columns")
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    assert response.status_code == 500, response.content
    assert response.json()["code"] == "not_moved"
    world.patient.refresh_from_db()
    assert world.patient.organization_id == world.sender.org.id


def test_a_pending_account_closure_follows_her_to_the_receiver(world, client, requested):
    """Phase 13: a closure request still waiting is decided by the hospital
    that has her now; the sender can no longer see it."""
    from momcare_platform.modules.pregnancy.privacy.models import AccountClosureRequest  # noqa: PLC0415

    asked = post(client, "/api/my-account/closure/", world.mother_auth, {"confirm": True})
    assert asked.status_code == 201
    closure = AccountClosureRequest.objects.get(user=world.patient.user)
    assert closure.organization_id == world.sender.org.id
    accepted = post(
        client,
        f"/api/patient-transfers/{requested['id']}/accept/",
        world.receiver_auth,
        {"location": str(world.r_branch.id)},
    )
    assert accepted.status_code == 200, accepted.content
    closure.refresh_from_db()
    assert closure.organization_id == world.receiver.org.id
    assert client.get(f"/api/account-closures/{closure.pk}/", **world.sender_auth).status_code == 404
    assert client.get(f"/api/account-closures/{closure.pk}/", **world.receiver_auth).status_code == 200
