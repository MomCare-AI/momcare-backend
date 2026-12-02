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
from django.db import models
from django.utils import timezone

from momcare_platform.modules.pregnancy.alerts.models import Alert, AlertEvent
from momcare_platform.modules.pregnancy.alerts.services import escalate_due_alerts
from momcare_platform.modules.pregnancy.transfers import services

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
    decided = moved | set(services.KEPT_WITH_SENDER)
    undecided = []
    for model in apps.get_models():
        key = (model._meta.app_label, model._meta.object_name)
        if key in PATIENT_MODELS or model._meta.app_label == "transfers" or not _has_org_column(model):
            continue
        # Holds her rows: points at her patient/pregnancy, or at a moved row.
        if _points_at(model, PATIENT_MODELS | moved) and key not in decided:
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
