"""Notification producers -- each one turns a real event elsewhere in the
system into notifications for the people at the hospital it happened to, so
they see it the next time they check the bell icon (Phase 7: one row per
person, through ``core.notifications.channels.notify``).
"""

import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from momcare_platform.core.notifications import recipients
from momcare_platform.core.notifications.channels import notify
from momcare_platform.core.notifications.models import Notification
from momcare_platform.core.patients.models import PatientJoinRequest

logger = logging.getLogger(__name__)


@receiver(post_save, sender=PatientJoinRequest, dispatch_uid="notify_hospital_of_join_request")
def notify_hospital_of_join_request(sender, instance, created, **kwargs):
    """A woman asked to join a hospital -- tell its staff (every hospital-side
    role, who can all open the request, as before Phase 7)."""
    if not created:
        return

    notify(
        recipients.hospital_staff(instance.organization_id),
        notification_type=Notification.TYPE_PATIENT_JOIN_REQUEST,
        text=f"{instance.user.get_full_name() or instance.user.email} has requested to join your hospital.",
        target_kind=Notification.TARGET_JOIN_REQUEST,
        target_id=instance.id,
    )
    logger.info(
        "Notified organization %s of join request %s",
        instance.organization_id,
        instance.id,
    )


@receiver(post_save, sender="organization.Organization", dispatch_uid="forget_cached_organization_access")
def forget_cached_organization_access(sender, instance, **kwargs):
    """A status or active change takes effect on the next request, not after the
    access cache expires (see ``organization/access.py``). Cleared on every
    save rather than only on a status change: a save is rare, a stale "allowed"
    after a suspension is the failure that matters."""
    from momcare_platform.core.organization.access import forget  # noqa: PLC0415

    # Now and again after commit: a request between the clear and the commit
    # cached the old row for ORG_STATUS_CACHE_SECONDS (a suspension late by 30 s).
    pk = instance.pk
    forget(pk)
    transaction.on_commit(lambda: forget(pk))
